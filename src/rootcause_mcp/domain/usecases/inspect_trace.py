import asyncio
from datetime import timedelta

from pydantic import Field

from rootcause_mcp.common.dates import parse_time_window, TimeWindow
from rootcause_mcp.common.enums import AdapterCapability
from rootcause_mcp.common.settings import ServiceBackendBindingConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import LogQuery, TelemetryAdapter
from rootcause_mcp.domain.contracts.usecase import InputData, OutputData, Usecase
from rootcause_mcp.domain.entities.evidence import BackendWarning
from rootcause_mcp.domain.entities.log_entry import LogEntry
from rootcause_mcp.domain.entities.trace import TraceSummary
from rootcause_mcp.domain.services.fan_out_service import FanOutResult, FanOutService
from rootcause_mcp.domain.services.noise_filter_service import NoiseFilterService
from rootcause_mcp.domain.services.response_budget_service import ResponseBudgetService


class InspectTraceInput(InputData):
    trace_id: str = Field(min_length=8)
    window: str | None = None
    include_correlated_logs: bool = True
    max_spans: int = Field(default=30, ge=5, le=200)


class InspectTraceOutput(OutputData):
    trace: TraceSummary
    backends_queried: list[str]
    warnings: list[BackendWarning]
    truncated: bool


class InspectTraceUsecase(Usecase):
    def __init__(
        self,
        fan_out_service: FanOutService,
        noise_filter_service: NoiseFilterService,
        budget_service: ResponseBudgetService,
    ) -> None:
        self.__fan_out_service = fan_out_service
        self.__noise_filter_service = noise_filter_service
        self.__budget_service = budget_service

    async def execute(self, data: InspectTraceInput) -> InspectTraceOutput:
        clean_trace_id = data.trace_id.strip().lower()
        hint_window = parse_time_window(window=data.window) if data.window else None

        trace_summary, queried, warnings = await self.__fan_out_service.query_trace(
            clean_trace_id,
            window=hint_window,
        )
        queried_set = set(queried)
        all_warnings = list(warnings)

        if data.include_correlated_logs:
            correlated, log_backends, log_warnings = await self.__fetch_correlated_logs(
                clean_trace_id,
                trace_summary,
            )
            queried_set.update(log_backends)
            all_warnings.extend(log_warnings)
            trace_summary = trace_summary.model_copy(update={'correlated_logs': correlated})

        budgeted_trace, truncated = self.__budget_service.budget_trace(
            trace_summary,
            max_spans=data.max_spans,
        )
        return InspectTraceOutput(
            trace=budgeted_trace,
            backends_queried=sorted(queried_set),
            warnings=all_warnings,
            truncated=truncated,
        )

    async def __fetch_correlated_logs(
        self,
        trace_id: str,
        trace_summary: TraceSummary,
    ) -> tuple[list[LogEntry], list[str], list[BackendWarning]]:
        configured_services = [svc for svc in trace_summary.services_involved if self.__fan_out_service.has_service(svc)]
        if not configured_services:
            return [], [], []

        trace_duration = timedelta(milliseconds=max(trace_summary.duration_ms, 1000.0))
        log_window = TimeWindow(
            start=trace_summary.start_time - timedelta(minutes=2),
            end=trace_summary.start_time + trace_duration + timedelta(minutes=2),
        )

        async def _query_svc_logs(svc_name: str) -> FanOutResult[LogEntry]:
            async def _call(
                adapter: TelemetryAdapter,
                binding: ServiceBackendBindingConfig,
            ) -> list[LogEntry]:
                return await adapter.query_logs(
                    LogQuery(
                        service=svc_name,
                        service_selector=binding.service_selector or svc_name,
                        window=log_window,
                        trace_id=trace_id,
                        limit=50,
                        binding_options=binding.options,
                    ),
                )

            return await self.__fan_out_service.query_service(svc_name, AdapterCapability.LOGS, _call)

        results = await asyncio.gather(*(_query_svc_logs(svc) for svc in configured_services))
        raw_logs: list[LogEntry] = []
        queried: list[str] = []
        warnings: list[BackendWarning] = []

        for res in results:
            raw_logs.extend(res.items)
            queried.extend(res.backends_queried)
            warnings.extend(res.warnings)

        filtered = self.__noise_filter_service.filter_logs(
            raw_logs,
            include_noise=True,
            deduplicate=False,
        )
        ordered = sorted(filtered.entries, key=lambda item: item.timestamp)
        return ordered, queried, warnings
