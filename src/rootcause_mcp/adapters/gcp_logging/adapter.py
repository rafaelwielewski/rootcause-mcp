from typing import Any

import httpx

from rootcause_mcp.adapters.gcp_logging.auth import (
    GcloudCliTokenProvider,
    GoogleAuthTokenProvider,
    StaticTokenProvider,
    TokenProvider,
)
from rootcause_mcp.adapters.gcp_logging.client import GcpLoggingClient
from rootcause_mcp.common.enums import AdapterCapability, Severity
from rootcause_mcp.common.errors import ConfigurationError
from rootcause_mcp.common.settings import BackendConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import ErrorGroupQuery, LogQuery, TelemetryAdapter
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.services.log_template_service import LogTemplateService

GCP_LOGGING_CAPABILITIES = frozenset(
    {
        AdapterCapability.LOGS,
        AdapterCapability.ERRORS,
    },
)


class GcpLoggingAdapter(TelemetryAdapter):
    def __init__(
        self,
        name: str,
        config: BackendConfig,
        http_client: httpx.AsyncClient,
        *,
        token_provider: TokenProvider | None = None,
        template_service: LogTemplateService | None = None,
    ) -> None:
        super().__init__(name, timeout_seconds=config.timeout_seconds)
        opts: dict[str, Any] = config.options

        project_id = opts.get('project_id')
        if not isinstance(project_id, str) or not project_id.strip():
            raise ConfigurationError(f"GCP Cloud Logging backend '{name}' requires a non-empty 'project_id' option.")

        base_url = str(opts.get('base_url', 'https://logging.googleapis.com'))
        resource_type = str(opts['resource_type']) if opts.get('resource_type') else None
        service_label_key = str(opts['service_label_key']) if opts.get('service_label_key') else None
        log_name = str(opts['log_name']) if opts.get('log_name') else None
        extra_filter = str(opts['extra_filter']) if opts.get('extra_filter') else None
        quota_project_id = str(opts['quota_project_id']) if opts.get('quota_project_id') else None
        impersonate_sa = str(opts['impersonate_service_account']) if opts.get('impersonate_service_account') else None

        resolved_provider: TokenProvider
        if token_provider is not None:
            resolved_provider = token_provider
        elif isinstance(opts.get('auth_token'), str) and opts['auth_token'].strip():
            resolved_provider = StaticTokenProvider(opts['auth_token'])
        elif isinstance(opts.get('gcloud_account'), str) and opts['gcloud_account'].strip():
            resolved_provider = GcloudCliTokenProvider(backend_name=name, account=opts['gcloud_account'])
        else:
            resolved_provider = GoogleAuthTokenProvider(
                backend_name=name,
                impersonate_service_account=impersonate_sa,
            )

        self.__template_service = template_service or LogTemplateService()
        self.__client = GcpLoggingClient(
            backend_name=name,
            project_id=project_id,
            base_url=base_url,
            http_client=http_client,
            token_provider=resolved_provider,
            template_service=self.__template_service,
            resource_type=resource_type,
            service_label_key=service_label_key,
            log_name=log_name,
            extra_filter=extra_filter,
            quota_project_id=quota_project_id,
        )

    @property
    def backend_type(self) -> str:
        return 'gcp_logging'

    @property
    def capabilities(self) -> frozenset[AdapterCapability]:
        return GCP_LOGGING_CAPABILITIES

    async def check_connectivity(self) -> bool:
        return await self.__client.check_connectivity()

    async def query_logs(self, query: LogQuery) -> list[LogEntry]:
        return await self.__client.query_logs(query)

    async def query_error_groups(self, query: ErrorGroupQuery) -> list[ErrorGroup]:
        log_rows = await self.__client.query_logs(
            LogQuery(
                service=query.service,
                service_selector=query.service_selector,
                window=query.window,
                min_severity=Severity.ERROR,
                query_text=query.query_text,
                limit=min(1000, max(200, query.limit * 20)),
                binding_options=query.binding_options,
            ),
        )
        groups = self.__template_service.group_error_logs(log_rows)
        return groups[: query.limit]
