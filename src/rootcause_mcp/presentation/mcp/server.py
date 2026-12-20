from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
from mcp.server.mcpserver import MCPServer

from rootcause_mcp import __version__
from rootcause_mcp.adapters.registry import AdapterBuilder
from rootcause_mcp.common.settings import AppConfig, load_app_config
from rootcause_mcp.domain.contracts.telemetry_adapter import TelemetryAdapter
from rootcause_mcp.domain.services.fan_out_service import FanOutService
from rootcause_mcp.domain.usecases.investigate_window import InvestigateWindowUsecase
from rootcause_mcp.domain.usecases.list_deployments import ListDeploymentsUsecase
from rootcause_mcp.presentation.factories.adapters import build_adapters
from rootcause_mcp.presentation.factories.services import build_fan_out_service
from rootcause_mcp.presentation.factories.usecases import (
    build_investigate_window_usecase,
    build_list_deployments_usecase,
)

SERVER_INSTRUCTIONS = (
    'Read-only production incident investigation server. '
    'Start with investigate_window to get a multi-signal health snapshot (error groups, RED metrics, recent deployments, '
    'and sample trace IDs) for a service, or list_deployments to check recent releases across services.'
)


@dataclass
class MCPContainer:
    config: AppConfig
    http_client: httpx.AsyncClient
    adapters: dict[str, TelemetryAdapter]
    fan_out_service: FanOutService
    investigate_window: InvestigateWindowUsecase
    list_deployments: ListDeploymentsUsecase


def build_container(
    config: AppConfig,
    http_client: httpx.AsyncClient,
    *,
    extra_builders: dict[str, AdapterBuilder] | None = None,
) -> MCPContainer:
    adapters = build_adapters(config, http_client, extra_builders=extra_builders)
    fan_out = build_fan_out_service(config, adapters)
    return MCPContainer(
        config=config,
        http_client=http_client,
        adapters=adapters,
        fan_out_service=fan_out,
        investigate_window=build_investigate_window_usecase(fan_out),
        list_deployments=build_list_deployments_usecase(fan_out),
    )


def create_mcp_server(
    *,
    config: AppConfig | None = None,
    config_path: Path | str | None = None,
    http_client: httpx.AsyncClient | None = None,
    extra_builders: dict[str, AdapterBuilder] | None = None,
) -> MCPServer[MCPContainer]:
    resolved_config = config if config is not None else load_app_config(config_path)

    @asynccontextmanager
    async def _lifespan(_server: MCPServer[MCPContainer]) -> AsyncIterator[MCPContainer]:
        if http_client is not None:
            yield build_container(resolved_config, http_client, extra_builders=extra_builders)
        else:
            async with httpx.AsyncClient(follow_redirects=True) as managed_client:
                yield build_container(resolved_config, managed_client, extra_builders=extra_builders)

    server = MCPServer(
        'rootcause-mcp',
        title='RootCause MCP',
        description='Read-only incident investigation across logs, errors, metrics, traces, and deployments.',
        instructions=SERVER_INSTRUCTIONS,
        version=__version__,
        log_level='WARNING',
        lifespan=_lifespan,
    )

    from rootcause_mcp.presentation.mcp.tools import register_tools

    register_tools(server)
    return server
