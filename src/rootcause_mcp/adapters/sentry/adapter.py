from typing import Any

import httpx

from rootcause_mcp.adapters.sentry.client import SentryClient
from rootcause_mcp.common.enums import AdapterCapability
from rootcause_mcp.common.errors import ConfigurationError
from rootcause_mcp.common.settings import BackendConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import DeploymentQuery, ErrorGroupQuery, TelemetryAdapter
from rootcause_mcp.domain.entities.deployment import DeploymentEvent
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.services.log_template_service import LogTemplateService

SENTRY_CAPABILITIES = frozenset(
    {
        AdapterCapability.ERRORS,
        AdapterCapability.DEPLOYMENTS,
    },
)


class SentryAdapter(TelemetryAdapter):
    def __init__(
        self,
        name: str,
        config: BackendConfig,
        http_client: httpx.AsyncClient,
        *,
        template_service: LogTemplateService | None = None,
    ) -> None:
        super().__init__(name, timeout_seconds=config.timeout_seconds)
        opts: dict[str, Any] = config.options

        organization = opts.get('organization')
        if not isinstance(organization, str) or not organization.strip():
            raise ConfigurationError(f"Sentry backend '{name}' requires a non-empty 'organization' option.")

        auth_token = opts.get('auth_token')
        if not isinstance(auth_token, str) or not auth_token.strip():
            raise ConfigurationError(f"Sentry backend '{name}' requires a non-empty 'auth_token' option (use an env var).")

        base_url = str(opts.get('base_url', 'https://sentry.io'))
        default_environment = str(opts['environment']) if opts.get('environment') else None
        enrich_top_issues = int(opts.get('enrich_top_issues', 3))

        self.__client = SentryClient(
            backend_name=name,
            organization=organization,
            base_url=base_url,
            auth_token=auth_token,
            http_client=http_client,
            template_service=template_service or LogTemplateService(),
            default_environment=default_environment,
            enrich_top_issues=enrich_top_issues,
        )

    @property
    def backend_type(self) -> str:
        return 'sentry'

    @property
    def capabilities(self) -> frozenset[AdapterCapability]:
        return SENTRY_CAPABILITIES

    async def check_connectivity(self) -> bool:
        return await self.__client.check_connectivity()

    async def query_error_groups(self, query: ErrorGroupQuery) -> list[ErrorGroup]:
        return await self.__client.query_error_groups(query)

    async def list_deployments(self, query: DeploymentQuery) -> list[DeploymentEvent]:
        return await self.__client.list_deployments(query)
