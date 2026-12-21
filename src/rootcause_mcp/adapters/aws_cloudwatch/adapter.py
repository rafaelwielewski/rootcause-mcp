from typing import Any

import httpx

from rootcause_mcp.adapters.aws_cloudwatch.alarms_client import CloudWatchAlarmsClient
from rootcause_mcp.adapters.aws_cloudwatch.logs_client import CloudWatchLogsClient
from rootcause_mcp.adapters.aws_cloudwatch.metrics_client import CloudWatchMetricsClient
from rootcause_mcp.adapters.aws_cloudwatch.session import build_boto3_clients
from rootcause_mcp.common.enums import AdapterCapability, Severity
from rootcause_mcp.common.errors import ConfigurationError
from rootcause_mcp.common.settings import BackendConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import (
    AlertQuery,
    ErrorGroupQuery,
    LogQuery,
    MetricQuery,
    TelemetryAdapter,
)
from rootcause_mcp.domain.entities.alert import AlertItem
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.entities.metric import MetricSeries
from rootcause_mcp.domain.services.log_template_service import LogTemplateService


class AwsCloudWatchAdapter(TelemetryAdapter):
    def __init__(
        self,
        name: str,
        config: BackendConfig,
        http_client: httpx.AsyncClient,
        *,
        logs_client: Any = None,
        cloudwatch_client: Any = None,
        template_service: LogTemplateService | None = None,
    ) -> None:
        super().__init__(name, timeout_seconds=config.timeout_seconds)
        del http_client  # AWS SDK uses boto3 clients; kept in signature for AdapterBuilder contract.
        opts: dict[str, Any] = config.options

        region = opts.get('region')
        if not isinstance(region, str) or not region.strip():
            raise ConfigurationError(f"AWS CloudWatch backend '{name}' requires a non-empty 'region' option (e.g. 'us-east-1').")
        region_str = region.strip()

        profile_name = str(opts['profile_name']) if opts.get('profile_name') else None
        role_arn = str(opts['role_arn']) if opts.get('role_arn') else None
        endpoint_url = str(opts['endpoint_url']) if opts.get('endpoint_url') else None
        log_group_prefix = str(opts.get('log_group_prefix', '/aws/lambda'))
        extra_log_groups = [str(g) for g in (opts.get('extra_log_groups') or []) if str(g).strip()]
        default_namespace = str(opts.get('namespace', 'AWS/Lambda'))
        default_alarm_prefix = str(opts['alarm_name_prefix']) if opts.get('alarm_name_prefix') else None

        enable_metrics = bool(opts.get('enable_metrics', True))
        enable_alerts = bool(opts.get('enable_alerts', True))

        caps: set[AdapterCapability] = {AdapterCapability.LOGS, AdapterCapability.ERRORS}
        if enable_metrics:
            caps.add(AdapterCapability.METRICS)
        if enable_alerts:
            caps.add(AdapterCapability.ALERTS)
        self.__capabilities = frozenset(caps)

        if logs_client is None or cloudwatch_client is None:
            built_logs, built_cw = build_boto3_clients(
                backend_name=name,
                region=region_str,
                profile_name=profile_name,
                role_arn=role_arn,
                endpoint_url=endpoint_url,
                timeout_seconds=config.timeout_seconds,
            )
            logs_client = logs_client or built_logs
            cloudwatch_client = cloudwatch_client or built_cw

        self.__template_service = template_service or LogTemplateService()
        self.__logs = CloudWatchLogsClient(
            backend_name=name,
            region=region_str,
            logs_client=logs_client,
            template_service=self.__template_service,
            log_group_prefix=log_group_prefix,
            extra_log_groups=extra_log_groups,
        )
        self.__metrics = CloudWatchMetricsClient(
            backend_name=name,
            region=region_str,
            cw_client=cloudwatch_client,
            default_namespace=default_namespace,
        )
        self.__alarms = CloudWatchAlarmsClient(
            backend_name=name,
            region=region_str,
            cw_client=cloudwatch_client,
            default_alarm_prefix=default_alarm_prefix,
        )

    @property
    def backend_type(self) -> str:
        return 'aws_cloudwatch'

    @property
    def capabilities(self) -> frozenset[AdapterCapability]:
        return self.__capabilities

    async def check_connectivity(self) -> bool:
        return await self.__logs.check_connectivity()

    async def query_logs(self, query: LogQuery) -> list[LogEntry]:
        return await self.__logs.query_logs(query)

    async def query_error_groups(self, query: ErrorGroupQuery) -> list[ErrorGroup]:
        log_rows = await self.__logs.query_logs(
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

    async def query_metrics(self, query: MetricQuery) -> list[MetricSeries]:
        if AdapterCapability.METRICS not in self.__capabilities:
            return await super().query_metrics(query)
        return await self.__metrics.query_metrics(query)

    async def list_alerts(self, query: AlertQuery) -> list[AlertItem]:
        if AdapterCapability.ALERTS not in self.__capabilities:
            return await super().list_alerts(query)
        return await self.__alarms.list_alerts(query)
