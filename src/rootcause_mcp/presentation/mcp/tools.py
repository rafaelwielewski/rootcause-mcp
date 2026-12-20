from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from rootcause_mcp.common.enums import MetricKind, Severity
from rootcause_mcp.common.errors import RootcauseError
from rootcause_mcp.domain.usecases.inspect_trace import InspectTraceInput
from rootcause_mcp.domain.usecases.investigate_window import InvestigateWindowInput
from rootcause_mcp.domain.usecases.list_deployments import ListDeploymentsInput
from rootcause_mcp.domain.usecases.list_error_groups import ListErrorGroupsInput
from rootcause_mcp.domain.usecases.list_services import ListServicesInput
from rootcause_mcp.domain.usecases.query_metrics import QueryMetricsInput
from rootcause_mcp.domain.usecases.search_logs import SearchLogsInput
from rootcause_mcp.presentation.mcp.server import MCPContainer


def _read_only_annotations(title: str) -> ToolAnnotations:
    return ToolAnnotations(
        title=title,
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=True,
    )


def register_tools(server: MCPServer[MCPContainer]) -> None:
    @server.tool(
        name='list_services',
        title='List Configured Services',
        annotations=_read_only_annotations('List Configured Services'),
    )
    async def list_services(
        ctx: Context[Any, MCPContainer],
        environment: Annotated[
            str | None,
            Field(description='Optional environment filter such as "production" or "staging".'),
        ] = None,
    ) -> dict[str, Any]:
        """List all configured services, their environments, mapped observability backends, and supported signal capabilities."""
        container = ctx.request_context.lifespan_context
        try:
            result = await container.list_services.execute(ListServicesInput(environment=environment))
            return result.model_dump(mode='json')
        except RootcauseError as exc:
            raise ToolError(exc.message) from exc

    @server.tool(
        name='investigate_window',
        title='Investigate Service Window',
        annotations=_read_only_annotations('Investigate Service Window'),
    )
    async def investigate_window(
        service: Annotated[str, Field(description='Configured service name to investigate (e.g. "checkout-service").')],
        ctx: Context[Any, MCPContainer],
        window: Annotated[
            str | None,
            Field(description='Relative lookback window such as "15m", "1h", "6h", "since yesterday". Defaults to "1h".'),
        ] = None,
        start: Annotated[
            str | None,
            Field(description='Explicit ISO-8601 UTC start timestamp. Omit when using relative "window".'),
        ] = None,
        end: Annotated[
            str | None,
            Field(description='Explicit ISO-8601 UTC end timestamp. Defaults to current UTC time when "start" is set.'),
        ] = None,
        top_errors_limit: Annotated[
            int,
            Field(ge=1, le=25, description='Maximum number of grouped error patterns to include.'),
        ] = 5,
    ) -> dict[str, Any]:
        """Triage a service window by correlating error groups, RED metrics vs baseline, deployments, alerts, and trace IDs."""
        container = ctx.request_context.lifespan_context
        try:
            result = await container.investigate_window.execute(
                InvestigateWindowInput(
                    service=service,
                    window=window,
                    start=start,
                    end=end,
                    top_errors_limit=top_errors_limit,
                ),
            )
            return result.model_dump(mode='json')
        except RootcauseError as exc:
            raise ToolError(exc.message) from exc

    @server.tool(
        name='search_logs',
        title='Search Service Logs',
        annotations=_read_only_annotations('Search Service Logs'),
    )
    async def search_logs(
        service: Annotated[str, Field(description='Configured service name whose logs should be searched.')],
        ctx: Context[Any, MCPContainer],
        window: Annotated[
            str | None,
            Field(description='Relative lookback window such as "15m", "2h", "since yesterday". Defaults to "1h".'),
        ] = None,
        start: Annotated[str | None, Field(description='Explicit ISO-8601 UTC start timestamp.')] = None,
        end: Annotated[str | None, Field(description='Explicit ISO-8601 UTC end timestamp.')] = None,
        min_severity: Annotated[
            Severity | None,
            Field(description='Minimum severity threshold: "debug", "info", "warning", "error", or "critical".'),
        ] = None,
        query_text: Annotated[
            str | None,
            Field(description='Case-insensitive substring or regex pattern to filter log messages.'),
        ] = None,
        trace_id: Annotated[
            str | None,
            Field(description='Exact trace ID to filter logs across structured fields or plain-text log lines.'),
        ] = None,
        deduplicate: Annotated[
            bool,
            Field(description='Collapse repeated log lines sharing the same normalized message template.'),
        ] = True,
        include_noise: Annotated[
            bool,
            Field(description='Set true to keep healthcheck/probe noise lines that are filtered out by default.'),
        ] = False,
        limit: Annotated[
            int,
            Field(ge=1, le=200, description='Maximum number of log entries to return within the response budget.'),
        ] = 25,
    ) -> dict[str, Any]:
        """Search, redact, filter noise, and deduplicate structured or free-text logs across all log backends of a service."""
        container = ctx.request_context.lifespan_context
        try:
            result = await container.search_logs.execute(
                SearchLogsInput(
                    service=service,
                    window=window,
                    start=start,
                    end=end,
                    min_severity=min_severity,
                    query_text=query_text,
                    trace_id=trace_id,
                    deduplicate=deduplicate,
                    include_noise=include_noise,
                    limit=limit,
                ),
            )
            return result.model_dump(mode='json')
        except RootcauseError as exc:
            raise ToolError(exc.message) from exc

    @server.tool(
        name='list_error_groups',
        title='List Grouped Errors',
        annotations=_read_only_annotations('List Grouped Errors'),
    )
    async def list_error_groups(
        service: Annotated[str, Field(description='Configured service name whose errors should be grouped.')],
        ctx: Context[Any, MCPContainer],
        window: Annotated[
            str | None,
            Field(description='Relative lookback window such as "30m", "2h", "since yesterday". Defaults to "1h".'),
        ] = None,
        start: Annotated[str | None, Field(description='Explicit ISO-8601 UTC start timestamp.')] = None,
        end: Annotated[str | None, Field(description='Explicit ISO-8601 UTC end timestamp.')] = None,
        query_text: Annotated[
            str | None,
            Field(description='Optional text filter over error messages or exception names.'),
        ] = None,
        limit: Annotated[
            int,
            Field(ge=1, le=50, description='Maximum number of distinct error groups to return.'),
        ] = 10,
    ) -> dict[str, Any]:
        """List top error patterns grouped by issue fingerprint or message template, including counts, release, and sample trace ID."""
        container = ctx.request_context.lifespan_context
        try:
            result = await container.list_error_groups.execute(
                ListErrorGroupsInput(
                    service=service,
                    window=window,
                    start=start,
                    end=end,
                    query_text=query_text,
                    limit=limit,
                ),
            )
            return result.model_dump(mode='json')
        except RootcauseError as exc:
            raise ToolError(exc.message) from exc

    @server.tool(
        name='query_metrics',
        title='Query Service Metrics',
        annotations=_read_only_annotations('Query Service Metrics'),
    )
    async def query_metrics(
        service: Annotated[str, Field(description='Configured service name to query metrics for.')],
        ctx: Context[Any, MCPContainer],
        window: Annotated[
            str | None,
            Field(description='Relative lookback window such as "15m", "1h", "6h". Defaults to "1h".'),
        ] = None,
        start: Annotated[str | None, Field(description='Explicit ISO-8601 UTC start timestamp.')] = None,
        end: Annotated[str | None, Field(description='Explicit ISO-8601 UTC end timestamp.')] = None,
        metric_kinds: Annotated[
            list[MetricKind] | None,
            Field(
                description=(
                    'Golden signals to fetch: "request_rate", "error_rate", "latency_p50", "latency_p95", '
                    '"latency_p99", "throttles". Defaults to request_rate, error_rate, latency_p95.'
                ),
            ),
        ] = None,
        custom_query: Annotated[
            str | None,
            Field(description='Optional backend-native metric expression when a custom metric is needed.'),
        ] = None,
        step_seconds: Annotated[
            int | None,
            Field(ge=5, le=3600, description='Optional resolution step in seconds.'),
        ] = None,
        max_points_per_series: Annotated[
            int,
            Field(ge=5, le=120, description='Maximum data points returned per metric series.'),
        ] = 30,
    ) -> dict[str, Any]:
        """Query golden RED/throttling metric time series for a service with automatic comparison against the preceding baseline window."""
        container = ctx.request_context.lifespan_context
        try:
            result = await container.query_metrics.execute(
                QueryMetricsInput(
                    service=service,
                    window=window,
                    start=start,
                    end=end,
                    metric_kinds=metric_kinds or [],
                    custom_query=custom_query,
                    step_seconds=step_seconds,
                    max_points_per_series=max_points_per_series,
                ),
            )
            return result.model_dump(mode='json')
        except RootcauseError as exc:
            raise ToolError(exc.message) from exc

    @server.tool(
        name='inspect_trace',
        title='Inspect Distributed Trace',
        annotations=_read_only_annotations('Inspect Distributed Trace'),
    )
    async def inspect_trace(
        trace_id: Annotated[str, Field(min_length=8, description='Hex trace ID obtained from errors, logs, or overview.')],
        ctx: Context[Any, MCPContainer],
        window: Annotated[
            str | None,
            Field(description='Optional lookback window hint such as "2h" for backends that partition traces by time.'),
        ] = None,
        include_correlated_logs: Annotated[
            bool,
            Field(description='Automatically fetch logs carrying this trace_id across all involved services.'),
        ] = True,
        max_spans: Annotated[
            int,
            Field(ge=5, le=200, description='Maximum spans returned in the span tree (root, errors, and slowest spans prioritized).'),
        ] = 30,
    ) -> dict[str, Any]:
        """Inspect a distributed trace by ID, ranking bottleneck/error spans and correlating cross-service logs."""
        container = ctx.request_context.lifespan_context
        try:
            result = await container.inspect_trace.execute(
                InspectTraceInput(
                    trace_id=trace_id,
                    window=window,
                    include_correlated_logs=include_correlated_logs,
                    max_spans=max_spans,
                ),
            )
            return result.model_dump(mode='json')
        except RootcauseError as exc:
            raise ToolError(exc.message) from exc

    @server.tool(
        name='list_deployments',
        title='List Service Deployments',
        annotations=_read_only_annotations('List Service Deployments'),
    )
    async def list_deployments(
        ctx: Context[Any, MCPContainer],
        service: Annotated[
            str | None,
            Field(description='Optional service name. When omitted, lists deployments across all configured services.'),
        ] = None,
        window: Annotated[
            str | None,
            Field(description='Relative lookback window such as "2h", "24h", "since yesterday". Defaults to "6h".'),
        ] = None,
        start: Annotated[str | None, Field(description='Explicit ISO-8601 UTC start timestamp.')] = None,
        end: Annotated[str | None, Field(description='Explicit ISO-8601 UTC end timestamp.')] = None,
        environment: Annotated[
            str | None,
            Field(description='Optional environment filter (e.g. "production", "staging").'),
        ] = None,
        limit: Annotated[
            int,
            Field(ge=1, le=100, description='Maximum number of deployment events to return.'),
        ] = 20,
    ) -> dict[str, Any]:
        """List recent releases, version changes, or deployment annotations for one or all configured services."""
        container = ctx.request_context.lifespan_context
        try:
            result = await container.list_deployments.execute(
                ListDeploymentsInput(
                    service=service,
                    window=window,
                    start=start,
                    end=end,
                    environment=environment,
                    limit=limit,
                ),
            )
            return result.model_dump(mode='json')
        except RootcauseError as exc:
            raise ToolError(exc.message) from exc
