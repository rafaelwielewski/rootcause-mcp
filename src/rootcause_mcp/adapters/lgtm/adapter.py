import asyncio
from typing import Any

import httpx

from rootcause_mcp.adapters.lgtm.grafana_client import GrafanaClient
from rootcause_mcp.adapters.lgtm.loki_client import LokiClient
from rootcause_mcp.adapters.lgtm.prometheus_client import PrometheusClient
from rootcause_mcp.adapters.lgtm.tempo_client import TempoClient
from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.enums import AdapterCapability, Severity
from rootcause_mcp.common.settings import BackendConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import (
    DeploymentQuery,
    ErrorGroupQuery,
    LogQuery,
    MetricQuery,
    TelemetryAdapter,
)
from rootcause_mcp.domain.entities.deployment import DeploymentEvent
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.entities.metric import MetricSeries
from rootcause_mcp.domain.entities.trace import TraceSummary
from rootcause_mcp.domain.services.log_template_service import LogTemplateService

LGTM_CAPABILITIES = frozenset(
    {
        AdapterCapability.LOGS,
        AdapterCapability.ERRORS,
        AdapterCapability.METRICS,
        AdapterCapability.TRACES,
        AdapterCapability.DEPLOYMENTS,
    },
)


class LgtmAdapter(TelemetryAdapter):
    def __init__(
        self,
        name: str,
        config: BackendConfig,
        http_client: httpx.AsyncClient,
        template_service: LogTemplateService | None = None,
    ) -> None:
        super().__init__(name, timeout_seconds=config.timeout_seconds)
        opts: dict[str, Any] = config.options
        grafana_url = str(opts.get('grafana_url', 'http://localhost:3000'))
        loki_url = str(opts.get('loki_url', 'http://localhost:3100'))
        tempo_url = str(opts.get('tempo_url', 'http://localhost:3200'))
        prometheus_url = str(opts.get('prometheus_url', 'http://localhost:9090'))
        stream_label = str(opts.get('stream_label', 'service_name'))

        grafana_headers: dict[str, str] = {}
        api_token = opts.get('grafana_api_token')
        if isinstance(api_token, str) and api_token.strip():
            grafana_headers['Authorization'] = f'Bearer {api_token.strip()}'

        self.__template_service = template_service or LogTemplateService()
        self.__loki = LokiClient(
            backend_name=name,
            base_url=loki_url,
            grafana_url=grafana_url,
            http_client=http_client,
            template_service=self.__template_service,
            stream_label=stream_label,
        )
        self.__prometheus = PrometheusClient(
            backend_name=name,
            base_url=prometheus_url,
            grafana_url=grafana_url,
            http_client=http_client,
        )
        self.__tempo = TempoClient(
            backend_name=name,
            base_url=tempo_url,
            grafana_url=grafana_url,
            http_client=http_client,
        )
        self.__grafana = GrafanaClient(
            backend_name=name,
            base_url=grafana_url,
            http_client=http_client,
            headers=grafana_headers,
        )

    @property
    def backend_type(self) -> str:
        return 'lgtm'

    @property
    def capabilities(self) -> frozenset[AdapterCapability]:
        return LGTM_CAPABILITIES

    async def check_connectivity(self) -> bool:
        checks = await asyncio.gather(
            self.__loki.check_connectivity(),
            self.__prometheus.check_connectivity(),
            self.__tempo.check_connectivity(),
            self.__grafana.check_connectivity(),
        )
        return all(checks)

    async def query_logs(self, query: LogQuery) -> list[LogEntry]:
        return await self.__loki.query_logs(query)

    async def query_error_groups(self, query: ErrorGroupQuery) -> list[ErrorGroup]:
        log_rows = await self.__loki.query_logs(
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
        if groups:
            for group in groups:
                if group.sample_trace_id is not None:
                    break
            else:
                error_traces = await self.__tempo.search_error_trace_ids(query.service_selector, query.window, limit=1)
                if error_traces:
                    groups[0].sample_trace_id = error_traces[0]
        return groups[: query.limit]

    async def query_metrics(self, query: MetricQuery) -> list[MetricSeries]:
        return await self.__prometheus.query_metrics(query)

    async def get_trace(self, trace_id: str, *, window: TimeWindow | None = None) -> TraceSummary:
        return await self.__tempo.get_trace(trace_id)

    async def search_trace_ids(
        self,
        service_selector: str,
        window: TimeWindow,
        *,
        min_duration_ms: int | None = None,
        errors_only: bool = False,
        limit: int = 5,
    ) -> list[str]:
        return await self.__tempo.search_trace_ids(
            service_selector,
            window,
            min_duration_ms=min_duration_ms,
            errors_only=errors_only,
            limit=limit,
        )

    async def list_deployments(self, query: DeploymentQuery) -> list[DeploymentEvent]:
        return await self.__grafana.list_deployments(query)
