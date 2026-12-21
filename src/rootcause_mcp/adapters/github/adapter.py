from typing import Any

import httpx

from rootcause_mcp.adapters.github.client import GitHubDeploymentsClient
from rootcause_mcp.common.enums import AdapterCapability
from rootcause_mcp.common.settings import BackendConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import DeploymentQuery, TelemetryAdapter
from rootcause_mcp.domain.entities.deployment import DeploymentEvent

GITHUB_CAPABILITIES = frozenset({AdapterCapability.DEPLOYMENTS})


class GitHubAdapter(TelemetryAdapter):
    def __init__(
        self,
        name: str,
        config: BackendConfig,
        http_client: httpx.AsyncClient,
    ) -> None:
        super().__init__(name, timeout_seconds=config.timeout_seconds)
        opts: dict[str, Any] = config.options
        base_url = str(opts.get('base_url', 'https://api.github.com'))
        auth_token = str(opts['auth_token']) if opts.get('auth_token') else None
        default_owner = str(opts['default_owner']) if opts.get('default_owner') else None
        default_source = str(opts.get('source', 'workflow_runs'))
        default_workflow = str(opts['workflow']) if opts.get('workflow') else None
        default_branch = str(opts['branch']) if opts.get('branch') else None

        self.__client = GitHubDeploymentsClient(
            backend_name=name,
            base_url=base_url,
            http_client=http_client,
            auth_token=auth_token,
            default_owner=default_owner,
            default_source=default_source,
            default_workflow=default_workflow,
            default_branch=default_branch,
        )

    @property
    def backend_type(self) -> str:
        return 'github'

    @property
    def capabilities(self) -> frozenset[AdapterCapability]:
        return GITHUB_CAPABILITIES

    async def check_connectivity(self) -> bool:
        return await self.__client.check_connectivity()

    async def list_deployments(self, query: DeploymentQuery) -> list[DeploymentEvent]:
        return await self.__client.list_deployments(query)
