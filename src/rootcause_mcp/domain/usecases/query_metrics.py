from datetime import datetime

from pydantic import Field

from rootcause_mcp.common.dates import parse_time_window
from rootcause_mcp.common.enums import AdapterCapability, MetricKind
from rootcause_mcp.common.settings import ServiceBackendBindingConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import MetricQuery, TelemetryAdapter
from rootcause_mcp.domain.contracts.usecase import InputData, OutputData, Usecase
from rootcause_mcp.domain.entities.evidence import BackendWarning
from rootcause_mcp.domain.entities.metric import MetricSeries
from rootcause_mcp.domain.services.fan_out_service import FanOutService
from rootcause_mcp.domain.services.response_budget_service import ResponseBudgetService


class QueryMetricsInput(InputData):
    service: str
    window: str | None = None
    start: str | None = None
    end: str | None = None
    metric_kinds: list[MetricKind] = Field(default_factory=list)
    custom_query: str | None = None
    step_seconds: int | None = Field(default=None, ge=5, le=3600)
    max_points_per_series: int = Field(default=30, ge=5, le=120)


class QueryMetricsOutput(OutputData):
    service: str
    window_start: datetime
    window_end: datetime
    series: list[MetricSeries]
    backends_queried: list[str]
    warnings: list[BackendWarning]
    truncated: bool


class QueryMetricsUsecase(Usecase):
    def __init__(
        self,
        fan_out_service: FanOutService,
        budget_service: ResponseBudgetService,
    ) -> None:
        self.__fan_out_service = fan_out_service
        self.__budget_service = budget_service

    async def execute(self, data: QueryMetricsInput) -> QueryMetricsOutput:
        time_window = parse_time_window(
            window=data.window if (data.window or data.start or data.end) else '1h',
            start=data.start,
            end=data.end,
        )

        async def _call(
            adapter: TelemetryAdapter,
            binding: ServiceBackendBindingConfig,
        ) -> list[MetricSeries]:
            return await adapter.query_metrics(
                MetricQuery(
                    service=data.service,
                    service_selector=binding.service_selector or data.service,
                    window=time_window,
                    metric_kinds=data.metric_kinds,
                    custom_query=data.custom_query,
                    step_seconds=data.step_seconds,
                    binding_options=binding.options,
                ),
            )

        res = await self.__fan_out_service.query_service(
            data.service,
            AdapterCapability.METRICS,
            _call,
        )
        compacted, truncated = self.__budget_service.downsample_metrics(
            res.items,
            max_points_per_series=data.max_points_per_series,
        )

        return QueryMetricsOutput(
            service=data.service,
            window_start=time_window.start,
            window_end=time_window.end,
            series=compacted,
            backends_queried=sorted(set(res.backends_queried)),
            warnings=res.warnings,
            truncated=truncated,
        )
