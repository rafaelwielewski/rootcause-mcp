from datetime import datetime

from pydantic import Field

from rootcause_mcp.common.dates import parse_time_window
from rootcause_mcp.common.enums import AdapterCapability, Severity
from rootcause_mcp.common.settings import ServiceBackendBindingConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import LogQuery, TelemetryAdapter
from rootcause_mcp.domain.contracts.usecase import InputData, OutputData, Usecase
from rootcause_mcp.domain.entities.evidence import BackendWarning
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.services.fan_out_service import FanOutService
from rootcause_mcp.domain.services.noise_filter_service import NoiseFilterService
from rootcause_mcp.domain.services.response_budget_service import ResponseBudgetService


class SearchLogsInput(InputData):
    service: str
    window: str | None = None
    start: str | None = None
    end: str | None = None
    min_severity: Severity | None = None
    query_text: str | None = None
    trace_id: str | None = None
    deduplicate: bool = True
    include_noise: bool = False
    limit: int = Field(default=25, ge=1, le=200)


class SearchLogsOutput(OutputData):
    service: str
    window_start: datetime
    window_end: datetime
    total_matched: int
    returned: int
    dropped_noise_count: int
    deduplicated_count: int
    truncated: bool
    logs: list[LogEntry]
    backends_queried: list[str]
    warnings: list[BackendWarning]


class SearchLogsUsecase(Usecase):
    def __init__(
        self,
        fan_out_service: FanOutService,
        noise_filter_service: NoiseFilterService,
        budget_service: ResponseBudgetService,
    ) -> None:
        self.__fan_out_service = fan_out_service
        self.__noise_filter_service = noise_filter_service
        self.__budget_service = budget_service

    async def execute(self, data: SearchLogsInput) -> SearchLogsOutput:
        time_window = parse_time_window(
            window=data.window if (data.window or data.start or data.end) else '1h',
            start=data.start,
            end=data.end,
        )
        fetch_limit = min(1000, max(150, data.limit * 10))

        async def _call(
            adapter: TelemetryAdapter,
            binding: ServiceBackendBindingConfig,
        ) -> list[LogEntry]:
            return await adapter.query_logs(
                LogQuery(
                    service=data.service,
                    service_selector=binding.service_selector or data.service,
                    window=time_window,
                    min_severity=data.min_severity,
                    query_text=data.query_text,
                    trace_id=data.trace_id,
                    limit=fetch_limit,
                    binding_options=binding.options,
                ),
            )

        raw_result = await self.__fan_out_service.query_service(
            data.service,
            AdapterCapability.LOGS,
            _call,
        )

        filtered = self.__noise_filter_service.filter_logs(
            raw_result.items,
            min_severity=data.min_severity,
            include_noise=data.include_noise,
            deduplicate=data.deduplicate,
        )
        budgeted = self.__budget_service.budget_logs(filtered.entries, limit=data.limit)

        return SearchLogsOutput(
            service=data.service,
            window_start=time_window.start,
            window_end=time_window.end,
            total_matched=budgeted.total_available,
            returned=budgeted.returned,
            dropped_noise_count=filtered.dropped_noise_count,
            deduplicated_count=filtered.deduplicated_count,
            truncated=budgeted.truncated,
            logs=budgeted.items,
            backends_queried=sorted(set(raw_result.backends_queried)),
            warnings=raw_result.warnings,
        )
