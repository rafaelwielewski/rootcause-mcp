from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from rootcause_mcp.common.errors import RootcauseError
from rootcause_mcp.domain.usecases.investigate_window import InvestigateWindowInput
from rootcause_mcp.domain.usecases.list_deployments import ListDeploymentsInput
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
        start: Annotated[
            str | None,
            Field(description='Explicit ISO-8601 UTC start timestamp.'),
        ] = None,
        end: Annotated[
            str | None,
            Field(description='Explicit ISO-8601 UTC end timestamp.'),
        ] = None,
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
