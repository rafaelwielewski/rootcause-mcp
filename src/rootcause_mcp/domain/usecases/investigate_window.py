import asyncio
from datetime import timedelta

from pydantic import Field

from rootcause_mcp.common.dates import parse_time_window, TimeWindow
from rootcause_mcp.common.enums import AdapterCapability, AlertState, HealthStatus, MetricKind, Severity
from rootcause_mcp.common.settings import ServiceBackendBindingConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import (
    AlertQuery,
    DeploymentQuery,
    ErrorGroupQuery,
    LogQuery,
    MetricQuery,
    TelemetryAdapter,
)
from rootcause_mcp.domain.contracts.usecase import InputData, Usecase
from rootcause_mcp.domain.entities.alert import AlertItem
from rootcause_mcp.domain.entities.deployment import DeploymentEvent
from rootcause_mcp.domain.entities.error_group import ErrorGroup
from rootcause_mcp.domain.entities.evidence import BackendWarning
from rootcause_mcp.domain.entities.investigation import WindowOverview
from rootcause_mcp.domain.entities.metric import MetricSeries
from rootcause_mcp.domain.services.fan_out_service import FanOutResult, FanOutService
from rootcause_mcp.domain.services.log_template_service import LogTemplateService
from rootcause_mcp.domain.services.noise_filter_service import NoiseFilterService
from rootcause_mcp.domain.services.response_budget_service import ResponseBudgetService

PRE_WINDOW_DEPLOY_LOOKBACK = timedelta(minutes=30)
OVERVIEW_MAX_METRIC_POINTS = 12


class InvestigateWindowInput(InputData):
    service: str
    window: str | None = None
    start: str | None = None
    end: str | None = None
    top_errors_limit: int = Field(default=5, ge=1, le=25)


class InvestigateWindowUsecase(Usecase):
    def __init__(
        self,
        fan_out_service: FanOutService,
        template_service: LogTemplateService,
        noise_filter_service: NoiseFilterService | None = None,
        budget_service: ResponseBudgetService | None = None,
    ) -> None:
        self.__fan_out_service = fan_out_service
        self.__template_service = template_service
        self.__noise_filter_service = noise_filter_service
        self.__budget_service = budget_service

    async def execute(self, data: InvestigateWindowInput) -> WindowOverview:
        time_window = parse_time_window(
            window=data.window if (data.window or data.start or data.end) else '1h',
            start=data.start,
            end=data.end,
        )
        environment = self.__fan_out_service.resolve_service_environment(data.service)
        deploy_window = TimeWindow(
            start=time_window.start - PRE_WINDOW_DEPLOY_LOOKBACK,
            end=time_window.end,
        )

        errors_res, fallback_logs_res, metrics_res, deploys_res, alerts_res = await asyncio.gather(
            self.__query_error_groups(data.service, time_window, data.top_errors_limit),
            self.__query_logs_only_errors(data.service, time_window, data.top_errors_limit),
            self.__query_golden_metrics(data.service, time_window),
            self.__query_deployments(data.service, environment, deploy_window),
            self.__query_alerts(data.service, time_window),
        )

        all_errors = [*errors_res.items, *fallback_logs_res.items]
        if self.__noise_filter_service is not None:
            all_errors = [self.__noise_filter_service.sanitize_error_group(g) for g in all_errors]
        all_errors.sort(key=lambda g: (-g.count, -g.last_seen.timestamp()))
        total_error_count = sum(group.count for group in all_errors)
        if self.__budget_service is not None:
            budgeted_errors = self.__budget_service.budget_error_groups(all_errors, limit=data.top_errors_limit)
            top_errors = budgeted_errors.items
            truncated = budgeted_errors.truncated
        else:
            truncated = len(all_errors) > data.top_errors_limit
            top_errors = all_errors[: data.top_errors_limit]

        compact_metrics = [
            series.model_copy(update={'points': series.points[-OVERVIEW_MAX_METRIC_POINTS:]}) for series in metrics_res.items
        ]
        deployments = sorted(deploys_res.items, key=lambda d: d.deployed_at, reverse=True)[:10]
        alerts = alerts_res.items

        sample_traces: list[str] = []
        for group in top_errors:
            if group.sample_trace_id and group.sample_trace_id not in sample_traces:
                sample_traces.append(group.sample_trace_id)
            if len(sample_traces) >= 5:
                break

        max_p95_ms = max(
            (s.summary_max or 0.0 for s in compact_metrics if s.metric_kind == MetricKind.LATENCY_P95),
            default=0.0,
        )
        if not sample_traces and max_p95_ms >= 400.0:
            slow_res = await self.__fan_out_service.query_service(
                data.service,
                AdapterCapability.TRACES,
                lambda adapter, binding: adapter.search_trace_ids(
                    binding.service_selector or data.service,
                    time_window,
                    min_duration_ms=int(max(300.0, max_p95_ms * 0.6)),
                    limit=3,
                ),
            )
            for tid in slow_res.items:
                if tid not in sample_traces:
                    sample_traces.append(tid)

        queried_backends = sorted(
            {
                *errors_res.backends_queried,
                *fallback_logs_res.backends_queried,
                *metrics_res.backends_queried,
                *deploys_res.backends_queried,
                *alerts_res.backends_queried,
            },
        )
        warnings: list[BackendWarning] = [
            *errors_res.warnings,
            *fallback_logs_res.warnings,
            *metrics_res.warnings,
            *deploys_res.warnings,
            *alerts_res.warnings,
        ]

        status = self.__classify_health(
            total_error_count=total_error_count,
            metrics=compact_metrics,
            alerts=alerts,
            queried_backends=queried_backends,
            warnings=warnings,
        )
        headline = self.__build_headline(
            service=data.service,
            status=status,
            total_error_count=total_error_count,
            top_errors=top_errors,
            metrics=compact_metrics,
            deployments=deployments,
            alerts=alerts,
        )

        return WindowOverview(
            service=data.service,
            environment=environment,
            window_start=time_window.start,
            window_end=time_window.end,
            status=status,
            headline=headline,
            error_count=total_error_count,
            top_errors=top_errors,
            key_metrics=compact_metrics,
            recent_deployments=deployments,
            active_alerts=alerts,
            sample_trace_ids=sample_traces,
            backends_queried=queried_backends,
            warnings=warnings,
            truncated=truncated,
        )

    async def __query_error_groups(
        self,
        service: str,
        window: TimeWindow,
        limit: int,
    ) -> FanOutResult[ErrorGroup]:
        async def _call(
            adapter: TelemetryAdapter,
            binding: ServiceBackendBindingConfig,
        ) -> list[ErrorGroup]:
            return await adapter.query_error_groups(
                ErrorGroupQuery(
                    service=service,
                    service_selector=binding.service_selector or service,
                    window=window,
                    limit=limit * 2,
                    binding_options=binding.options,
                ),
            )

        return await self.__fan_out_service.query_service(service, AdapterCapability.ERRORS, _call)

    async def __query_logs_only_errors(
        self,
        service: str,
        window: TimeWindow,
        limit: int,
    ) -> FanOutResult[ErrorGroup]:
        async def _call(
            adapter: TelemetryAdapter,
            binding: ServiceBackendBindingConfig,
        ) -> list[ErrorGroup]:
            if adapter.supports(AdapterCapability.ERRORS):
                return []
            logs = await adapter.query_logs(
                LogQuery(
                    service=service,
                    service_selector=binding.service_selector or service,
                    window=window,
                    min_severity=Severity.ERROR,
                    limit=min(500, limit * 40),
                    binding_options=binding.options,
                ),
            )
            return self.__template_service.group_error_logs(logs)

        return await self.__fan_out_service.query_service(service, AdapterCapability.LOGS, _call)

    async def __query_golden_metrics(
        self,
        service: str,
        window: TimeWindow,
    ) -> FanOutResult[MetricSeries]:
        async def _call(
            adapter: TelemetryAdapter,
            binding: ServiceBackendBindingConfig,
        ) -> list[MetricSeries]:
            return await adapter.query_metrics(
                MetricQuery(
                    service=service,
                    service_selector=binding.service_selector or service,
                    window=window,
                    metric_kinds=[
                        MetricKind.REQUEST_RATE,
                        MetricKind.ERROR_RATE,
                        MetricKind.LATENCY_P95,
                        MetricKind.THROTTLES,
                    ],
                    binding_options=binding.options,
                ),
            )

        return await self.__fan_out_service.query_service(service, AdapterCapability.METRICS, _call)

    async def __query_deployments(
        self,
        service: str,
        environment: str,
        window: TimeWindow,
    ) -> FanOutResult[DeploymentEvent]:
        async def _call(
            adapter: TelemetryAdapter,
            binding: ServiceBackendBindingConfig,
        ) -> list[DeploymentEvent]:
            return await adapter.list_deployments(
                DeploymentQuery(
                    service=service,
                    service_selector=binding.service_selector or service,
                    window=window,
                    environment=environment,
                    limit=10,
                    binding_options=binding.options,
                ),
            )

        return await self.__fan_out_service.query_service(service, AdapterCapability.DEPLOYMENTS, _call)

    async def __query_alerts(
        self,
        service: str,
        window: TimeWindow,
    ) -> FanOutResult[AlertItem]:
        async def _call(
            adapter: TelemetryAdapter,
            binding: ServiceBackendBindingConfig,
        ) -> list[AlertItem]:
            return await adapter.list_alerts(
                AlertQuery(
                    service=service,
                    service_selector=binding.service_selector or service,
                    window=window,
                    only_firing=True,
                    binding_options=binding.options,
                ),
            )

        return await self.__fan_out_service.query_service(service, AdapterCapability.ALERTS, _call)

    def __classify_health(
        self,
        *,
        total_error_count: int,
        metrics: list[MetricSeries],
        alerts: list[AlertItem],
        queried_backends: list[str],
        warnings: list[BackendWarning],
    ) -> HealthStatus:
        if not queried_backends or (warnings and len(warnings) >= len(queried_backends) and total_error_count == 0 and not metrics):
            return HealthStatus.UNKNOWN

        has_critical_alert = any(a.state == AlertState.FIRING and a.severity == Severity.CRITICAL for a in alerts)
        has_firing_alert = any(a.state == AlertState.FIRING for a in alerts)

        error_ratio_max = 0.0
        p95_delta_pct = 0.0
        p95_max = 0.0
        throttle_max = 0.0

        for series in metrics:
            if series.metric_kind == MetricKind.ERROR_RATE and series.summary_max is not None:
                error_ratio_max = max(error_ratio_max, series.summary_max)
            elif series.metric_kind == MetricKind.LATENCY_P95:
                if series.summary_max is not None:
                    p95_max = max(p95_max, series.summary_max)
                if series.baseline and series.baseline.delta_pct is not None:
                    p95_delta_pct = max(p95_delta_pct, series.baseline.delta_pct)
            elif series.metric_kind == MetricKind.THROTTLES and series.summary_max is not None:
                throttle_max = max(throttle_max, series.summary_max)

        if has_critical_alert or error_ratio_max >= 0.05 or total_error_count >= 10:
            return HealthStatus.CRITICAL
        if has_firing_alert or total_error_count > 0 or p95_delta_pct >= 100.0 or p95_max >= 500.0 or throttle_max > 0.0:
            return HealthStatus.DEGRADED
        return HealthStatus.HEALTHY

    def __build_headline(
        self,
        *,
        service: str,
        status: HealthStatus,
        total_error_count: int,
        top_errors: list[ErrorGroup],
        metrics: list[MetricSeries],
        deployments: list[DeploymentEvent],
        alerts: list[AlertItem],
    ) -> str:
        fragments = [f'{status.value.upper()} on {service}']

        if total_error_count > 0 and top_errors:
            fragments.append(f'{total_error_count} error(s), top="{top_errors[0].title}" ({top_errors[0].count}x)')
        else:
            fragments.append('0 logged errors')

        for series in metrics:
            if series.metric_kind == MetricKind.ERROR_RATE and series.summary_avg is not None and series.summary_avg > 0:
                fragments.append(f'5xx_ratio_avg={series.summary_avg:.2%}')
            elif series.metric_kind == MetricKind.LATENCY_P95 and series.summary_avg is not None:
                delta_str = (
                    f' ({series.baseline.delta_pct:+.0f}% vs baseline)' if series.baseline and series.baseline.delta_pct is not None else ''
                )
                fragments.append(f'p95_avg={series.summary_avg:.1f}ms{delta_str}')
            elif series.metric_kind == MetricKind.THROTTLES and series.summary_max is not None and series.summary_max > 0:
                fragments.append(f'429_rate_max={series.summary_max:.2f} req/s')

        if deployments:
            latest_dep = deployments[0]
            fragments.append(f'latest_deploy={latest_dep.version} at {latest_dep.deployed_at.isoformat()}')

        if alerts:
            fragments.append(f'{len(alerts)} firing alert(s)')

        return '; '.join(fragments)
