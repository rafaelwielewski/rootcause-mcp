from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer

from rootcause_mcp import __version__
from rootcause_mcp.adapters.registry import AdapterBuilder
from rootcause_mcp.common.settings import AppConfig, load_app_config
from rootcause_mcp.domain.contracts.telemetry_adapter import TelemetryAdapter
from rootcause_mcp.domain.services.fan_out_service import FanOutService
from rootcause_mcp.domain.services.noise_filter_service import NoiseFilterService
from rootcause_mcp.domain.services.response_budget_service import ResponseBudgetService
from rootcause_mcp.domain.usecases.inspect_trace import InspectTraceUsecase
from rootcause_mcp.domain.usecases.investigate_window import InvestigateWindowUsecase
from rootcause_mcp.domain.usecases.list_deployments import ListDeploymentsUsecase
from rootcause_mcp.domain.usecases.list_error_groups import ListErrorGroupsUsecase
from rootcause_mcp.domain.usecases.list_services import ListServicesUsecase
from rootcause_mcp.domain.usecases.query_metrics import QueryMetricsUsecase
from rootcause_mcp.domain.usecases.search_logs import SearchLogsUsecase
from rootcause_mcp.presentation.factories.adapters import build_adapters
from rootcause_mcp.presentation.factories.services import (
    build_fan_out_service,
    build_noise_filter_service,
    build_response_budget_service,
)
from rootcause_mcp.presentation.factories.usecases import (
    build_inspect_trace_usecase,
    build_investigate_window_usecase,
    build_list_deployments_usecase,
    build_list_error_groups_usecase,
    build_list_services_usecase,
    build_query_metrics_usecase,
    build_search_logs_usecase,
)

SERVER_INSTRUCTIONS = (
    'Read-only production incident investigation server. '
    'Recommended workflow: (1) read service://catalog or call list_services to discover configured services and capabilities; '
    '(2) call investigate_window for a fast multi-signal health snapshot; '
    '(3) drill down with inspect_trace, search_logs, list_error_groups, query_metrics, or list_deployments.'
)


@dataclass
class MCPContainer:
    config: AppConfig
    http_client: httpx.AsyncClient
    adapters: dict[str, TelemetryAdapter]
    fan_out_service: FanOutService
    noise_filter_service: NoiseFilterService
    budget_service: ResponseBudgetService
    list_services: ListServicesUsecase
    investigate_window: InvestigateWindowUsecase
    search_logs: SearchLogsUsecase
    list_error_groups: ListErrorGroupsUsecase
    query_metrics: QueryMetricsUsecase
    inspect_trace: InspectTraceUsecase
    list_deployments: ListDeploymentsUsecase


def build_container(
    config: AppConfig,
    http_client: httpx.AsyncClient,
    *,
    extra_builders: dict[str, AdapterBuilder] | None = None,
) -> MCPContainer:
    adapters = build_adapters(config, http_client, extra_builders=extra_builders)
    fan_out = build_fan_out_service(config, adapters)
    noise_filter = build_noise_filter_service(config.noise_filter)
    budget = build_response_budget_service(config.response_budget)
    return MCPContainer(
        config=config,
        http_client=http_client,
        adapters=adapters,
        fan_out_service=fan_out,
        noise_filter_service=noise_filter,
        budget_service=budget,
        list_services=build_list_services_usecase(fan_out),
        investigate_window=build_investigate_window_usecase(fan_out, noise_filter, budget),
        search_logs=build_search_logs_usecase(fan_out, noise_filter, budget),
        list_error_groups=build_list_error_groups_usecase(fan_out, noise_filter, budget),
        query_metrics=build_query_metrics_usecase(fan_out, budget),
        inspect_trace=build_inspect_trace_usecase(fan_out, noise_filter, budget),
        list_deployments=build_list_deployments_usecase(fan_out),
    )


def create_mcp_server(
    *,
    config: AppConfig | None = None,
    config_path: Path | str | None = None,
    http_client: httpx.AsyncClient | None = None,
    extra_builders: dict[str, AdapterBuilder] | None = None,
    auth: AuthSettings | None = None,
    token_verifier: TokenVerifier | None = None,
) -> MCPServer[MCPContainer]:
    resolved_config = config if config is not None else load_app_config(config_path)
    active_container: list[MCPContainer] = []

    def _get_active_container() -> MCPContainer | None:
        return active_container[0] if active_container else None

    @asynccontextmanager
    async def _lifespan(_server: MCPServer[MCPContainer]) -> AsyncIterator[MCPContainer]:
        if http_client is not None:
            container = build_container(resolved_config, http_client, extra_builders=extra_builders)
            active_container.append(container)
            try:
                yield container
            finally:
                active_container.clear()
        else:
            async with httpx.AsyncClient(follow_redirects=True) as managed_client:
                container = build_container(resolved_config, managed_client, extra_builders=extra_builders)
                active_container.append(container)
                try:
                    yield container
                finally:
                    active_container.clear()

    server = MCPServer(
        'rootcause-mcp',
        title='RootCause MCP',
        description='Read-only incident investigation across logs, errors, metrics, traces, and deployments.',
        instructions=SERVER_INSTRUCTIONS,
        version=__version__,
        log_level='WARNING',
        lifespan=_lifespan,
        auth=auth,
        token_verifier=token_verifier,
    )

    from rootcause_mcp.presentation.mcp.prompts import register_prompts
    from rootcause_mcp.presentation.mcp.resources import register_resources
    from rootcause_mcp.presentation.mcp.tools import register_tools

    register_tools(server)
    register_resources(server, _get_active_container)
    register_prompts(server)
    return server
