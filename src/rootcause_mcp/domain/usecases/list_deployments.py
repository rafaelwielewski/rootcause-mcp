import asyncio
from datetime import datetime

from pydantic import Field

from rootcause_mcp.common.dates import parse_time_window
from rootcause_mcp.common.enums import AdapterCapability
from rootcause_mcp.common.settings import ServiceBackendBindingConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import DeploymentQuery, TelemetryAdapter
from rootcause_mcp.domain.contracts.usecase import InputData, OutputData, Usecase
from rootcause_mcp.domain.entities.deployment import DeploymentEvent
from rootcause_mcp.domain.entities.evidence import BackendWarning
from rootcause_mcp.domain.services.fan_out_service import FanOutResult, FanOutService


class ListDeploymentsInput(InputData):
    service: str | None = None
    window: str | None = None
    start: str | None = None
    end: str | None = None
    environment: str | None = None
    limit: int = Field(default=20, ge=1, le=100)


class ListDeploymentsOutput(OutputData):
    window_start: datetime
    window_end: datetime
    total_found: int
    deployments: list[DeploymentEvent]
    backends_queried: list[str]
    warnings: list[BackendWarning]


class ListDeploymentsUsecase(Usecase):
    def __init__(self, fan_out_service: FanOutService) -> None:
        self.__fan_out_service = fan_out_service

    async def execute(self, data: ListDeploymentsInput) -> ListDeploymentsOutput:
        time_window = parse_time_window(
            window=data.window if (data.window or data.start or data.end) else '6h',
            start=data.start,
            end=data.end,
        )
        target_services = [data.service] if data.service else self.__fan_out_service.list_service_names()

        async def _query_one_service(svc_name: str) -> FanOutResult[DeploymentEvent]:
            resolved_env = data.environment or self.__fan_out_service.resolve_service_environment(svc_name)

            async def _call(
                adapter: TelemetryAdapter,
                binding: ServiceBackendBindingConfig,
            ) -> list[DeploymentEvent]:
                return await adapter.list_deployments(
                    DeploymentQuery(
                        service=svc_name,
                        service_selector=binding.service_selector or svc_name,
                        window=time_window,
                        environment=resolved_env,
                        limit=data.limit,
                        binding_options=binding.options,
                    ),
                )

            return await self.__fan_out_service.query_service(
                svc_name,
                AdapterCapability.DEPLOYMENTS,
                _call,
            )

        results = await asyncio.gather(*(_query_one_service(svc) for svc in target_services))

        seen_keys: set[tuple[str, str, str]] = set()
        merged: list[DeploymentEvent] = []
        queried_backends: set[str] = set()
        warnings: list[BackendWarning] = []

        for res in results:
            queried_backends.update(res.backends_queried)
            warnings.extend(res.warnings)
            for dep in res.items:
                dedup_key = (dep.service, dep.backend, dep.deployment_id)
                if dedup_key not in seen_keys:
                    seen_keys.add(dedup_key)
                    merged.append(dep)

        merged.sort(key=lambda d: d.deployed_at, reverse=True)
        return ListDeploymentsOutput(
            window_start=time_window.start,
            window_end=time_window.end,
            total_found=len(merged),
            deployments=merged[: data.limit],
            backends_queried=sorted(queried_backends),
            warnings=warnings,
        )
