import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx

from rootcause_mcp.common.enums import AdapterCapability
from rootcause_mcp.common.errors import AdapterError, ServiceNotFoundError
from rootcause_mcp.common.settings import AppConfig, ServiceBackendBindingConfig, ServiceConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import TelemetryAdapter
from rootcause_mcp.domain.entities.evidence import BackendWarning


@dataclass
class FanOutResult[T]:
    items: list[T] = field(default_factory=list)
    backends_queried: list[str] = field(default_factory=list)
    warnings: list[BackendWarning] = field(default_factory=list)


class FanOutService:
    def __init__(self, config: AppConfig, adapters: dict[str, TelemetryAdapter]) -> None:
        self.__config = config
        self.__adapters = adapters

    def get_service_config(self, service: str) -> ServiceConfig:
        service_cfg = self.__config.services.get(service)
        if service_cfg is None:
            raise ServiceNotFoundError(service)
        return service_cfg

    def list_service_names(self) -> list[str]:
        return sorted(self.__config.services.keys())

    def resolve_service_environment(self, service: str) -> str:
        service_cfg = self.get_service_config(service)
        return service_cfg.environment or self.__config.default_environment

    async def query_service[T](
        self,
        service: str,
        capability: AdapterCapability,
        call_fn: Callable[[TelemetryAdapter, ServiceBackendBindingConfig], Awaitable[list[T]]],
    ) -> FanOutResult[T]:
        service_cfg = self.get_service_config(service)
        eligible: list[tuple[TelemetryAdapter, ServiceBackendBindingConfig]] = []

        for binding in service_cfg.backends:
            adapter = self.__adapters.get(binding.backend)
            if adapter is not None and adapter.supports(capability):
                eligible.append((adapter, binding))

        if not eligible:
            return FanOutResult()

        async def _invoke(
            adapter: TelemetryAdapter,
            binding: ServiceBackendBindingConfig,
        ) -> tuple[str, list[T] | None, BackendWarning | None]:
            try:
                rows = await asyncio.wait_for(
                    call_fn(adapter, binding),
                    timeout=adapter.timeout_seconds,
                )
                return adapter.name, rows, None
            except TimeoutError:
                return (
                    adapter.name,
                    None,
                    BackendWarning(
                        backend=adapter.name,
                        capability=capability,
                        error_type='timeout',
                        message=f'Timed out after {adapter.timeout_seconds:.1f}s while querying {capability.value}.',
                    ),
                )
            except httpx.TimeoutException:
                return (
                    adapter.name,
                    None,
                    BackendWarning(
                        backend=adapter.name,
                        capability=capability,
                        error_type='timeout',
                        message=f'HTTP request timed out while querying {capability.value}.',
                    ),
                )
            except AdapterError as exc:
                return (
                    adapter.name,
                    None,
                    BackendWarning(
                        backend=adapter.name,
                        capability=capability,
                        error_type=exc.code,
                        message=exc.message,
                    ),
                )
            except Exception as exc:
                return (
                    adapter.name,
                    None,
                    BackendWarning(
                        backend=adapter.name,
                        capability=capability,
                        error_type=type(exc).__name__,
                        message=str(exc),
                    ),
                )

        outcomes = await asyncio.gather(*(_invoke(adapter, binding) for adapter, binding in eligible))

        merged_items: list[T] = []
        queried: list[str] = []
        warnings: list[BackendWarning] = []

        for backend_name, rows, warning in outcomes:
            queried.append(backend_name)
            if rows is not None:
                merged_items.extend(rows)
            if warning is not None:
                warnings.append(warning)

        return FanOutResult(items=merged_items, backends_queried=queried, warnings=warnings)
