import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx

from rootcause_mcp.common.dates import TimeWindow
from rootcause_mcp.common.enums import AdapterCapability
from rootcause_mcp.common.errors import AdapterError, ServiceNotFoundError, TraceNotFoundError
from rootcause_mcp.common.settings import AppConfig, ServiceBackendBindingConfig, ServiceConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import TelemetryAdapter
from rootcause_mcp.domain.entities.evidence import BackendWarning
from rootcause_mcp.domain.entities.service import BackendBinding, ServiceDescriptor
from rootcause_mcp.domain.entities.trace import TraceSummary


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

    def has_service(self, service: str) -> bool:
        return service in self.__config.services

    def resolve_service_environment(self, service: str) -> str:
        service_cfg = self.get_service_config(service)
        return service_cfg.environment or self.__config.default_environment

    def build_service_descriptors(self, *, environment: str | None = None) -> list[ServiceDescriptor]:
        descriptors: list[ServiceDescriptor] = []
        for svc_name in self.list_service_names():
            svc_cfg = self.__config.services[svc_name]
            resolved_env = svc_cfg.environment or self.__config.default_environment
            if environment and resolved_env.lower() != environment.lower():
                continue

            bindings: list[BackendBinding] = []
            merged_caps: set[AdapterCapability] = set()
            for b_cfg in svc_cfg.backends:
                adapter = self.__adapters.get(b_cfg.backend)
                if adapter is None:
                    continue
                caps = sorted(adapter.capabilities, key=lambda c: c.value)
                merged_caps.update(caps)
                bindings.append(
                    BackendBinding(
                        backend=b_cfg.backend,
                        backend_type=adapter.backend_type,
                        service_selector=b_cfg.service_selector or svc_name,
                        capabilities=caps,
                        options=b_cfg.options,
                    ),
                )

            descriptors.append(
                ServiceDescriptor(
                    name=svc_name,
                    environment=resolved_env,
                    description=svc_cfg.description,
                    owner=svc_cfg.owner,
                    repository=svc_cfg.repository,
                    tags=svc_cfg.tags,
                    backends=bindings,
                    capabilities=sorted(merged_caps, key=lambda c: c.value),
                ),
            )
        return descriptors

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

    async def query_trace(
        self,
        trace_id: str,
        *,
        window: TimeWindow | None = None,
    ) -> tuple[TraceSummary, list[str], list[BackendWarning]]:
        trace_adapters = [adapter for adapter in self.__adapters.values() if adapter.supports(AdapterCapability.TRACES)]
        if not trace_adapters:
            raise TraceNotFoundError(trace_id)

        async def _fetch(adapter: TelemetryAdapter) -> tuple[str, TraceSummary | None, BackendWarning | None]:
            try:
                summary = await asyncio.wait_for(
                    adapter.get_trace(trace_id, window=window),
                    timeout=adapter.timeout_seconds,
                )
                return adapter.name, summary, None
            except TraceNotFoundError:
                return adapter.name, None, None
            except (TimeoutError, httpx.TimeoutException):
                return (
                    adapter.name,
                    None,
                    BackendWarning(
                        backend=adapter.name,
                        capability=AdapterCapability.TRACES,
                        error_type='timeout',
                        message=f'Timed out while fetching trace {trace_id}.',
                    ),
                )
            except AdapterError as exc:
                return (
                    adapter.name,
                    None,
                    BackendWarning(
                        backend=adapter.name,
                        capability=AdapterCapability.TRACES,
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
                        capability=AdapterCapability.TRACES,
                        error_type=type(exc).__name__,
                        message=str(exc),
                    ),
                )

        outcomes = await asyncio.gather(*(_fetch(adapter) for adapter in trace_adapters))
        queried = [name for name, _, _ in outcomes]
        warnings = [w for _, _, w in outcomes if w is not None]
        found = [summary for _, summary, _ in outcomes if summary is not None]

        if not found:
            raise TraceNotFoundError(trace_id)

        best_trace = max(found, key=lambda t: t.span_count)
        return best_trace, queried, warnings
