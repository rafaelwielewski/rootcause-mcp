import asyncio
from datetime import datetime

from pydantic import Field

from rootcause_mcp.common.dates import parse_time_window
from rootcause_mcp.common.enums import AdapterCapability, Severity
from rootcause_mcp.common.settings import ServiceBackendBindingConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import ErrorGroupQuery, LogQuery, TelemetryAdapter
from rootcause_mcp.domain.contracts.usecase import InputData, OutputData, Usecase
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.entities.evidence import BackendWarning
from rootcause_mcp.domain.services.fan_out_service import FanOutService
from rootcause_mcp.domain.services.log_template_service import LogTemplateService
from rootcause_mcp.domain.services.noise_filter_service import NoiseFilterService
from rootcause_mcp.domain.services.response_budget_service import ResponseBudgetService


class ListErrorGroupsInput(InputData):
    service: str
    window: str | None = None
    start: str | None = None
    end: str | None = None
    query_text: str | None = None
    limit: int = Field(default=10, ge=1, le=50)


class ListErrorGroupsOutput(OutputData):
    service: str
    window_start: datetime
    window_end: datetime
    total_error_occurrences: int
    total_groups: int
    returned_groups: int
    truncated: bool
    error_groups: list[ErrorGroup]
    backends_queried: list[str]
    warnings: list[BackendWarning]


class ListErrorGroupsUsecase(Usecase):
    def __init__(
        self,
        fan_out_service: FanOutService,
        template_service: LogTemplateService,
        noise_filter_service: NoiseFilterService,
        budget_service: ResponseBudgetService,
    ) -> None:
        self.__fan_out_service = fan_out_service
        self.__template_service = template_service
        self.__noise_filter_service = noise_filter_service
        self.__budget_service = budget_service

    async def execute(self, data: ListErrorGroupsInput) -> ListErrorGroupsOutput:
        time_window = parse_time_window(
            window=data.window if (data.window or data.start or data.end) else '1h',
            start=data.start,
            end=data.end,
        )

        async def _call_errors(
            adapter: TelemetryAdapter,
            binding: ServiceBackendBindingConfig,
        ) -> list[ErrorGroup]:
            return await adapter.query_error_groups(
                ErrorGroupQuery(
                    service=data.service,
                    service_selector=binding.service_selector or data.service,
                    window=time_window,
                    query_text=data.query_text,
                    limit=min(200, data.limit * 3),
                    binding_options=binding.options,
                ),
            )

        async def _call_logs_fallback(
            adapter: TelemetryAdapter,
            binding: ServiceBackendBindingConfig,
        ) -> list[ErrorGroup]:
            if adapter.supports(AdapterCapability.ERRORS):
                return []
            logs = await adapter.query_logs(
                LogQuery(
                    service=data.service,
                    service_selector=binding.service_selector or data.service,
                    window=time_window,
                    min_severity=Severity.ERROR,
                    query_text=data.query_text,
                    limit=min(1000, data.limit * 40),
                    binding_options=binding.options,
                ),
            )
            return self.__template_service.group_error_logs(logs)

        errors_res, logs_fallback_res = await asyncio.gather(
            self.__fan_out_service.query_service(data.service, AdapterCapability.ERRORS, _call_errors),
            self.__fan_out_service.query_service(data.service, AdapterCapability.LOGS, _call_logs_fallback),
        )

        sanitized = [self.__noise_filter_service.sanitize_error_group(group) for group in [*errors_res.items, *logs_fallback_res.items]]
        sanitized.sort(key=lambda g: (-g.count, -g.last_seen.timestamp()))
        total_occurrences = sum(g.count for g in sanitized)
        budgeted = self.__budget_service.budget_error_groups(sanitized, limit=data.limit)

        queried = sorted({*errors_res.backends_queried, *logs_fallback_res.backends_queried})
        warnings = [*errors_res.warnings, *logs_fallback_res.warnings]

        return ListErrorGroupsOutput(
            service=data.service,
            window_start=time_window.start,
            window_end=time_window.end,
            total_error_occurrences=total_occurrences,
            total_groups=budgeted.total_available,
            returned_groups=budgeted.returned,
            truncated=budgeted.truncated,
            error_groups=budgeted.items,
            backends_queried=queried,
            warnings=warnings,
        )
