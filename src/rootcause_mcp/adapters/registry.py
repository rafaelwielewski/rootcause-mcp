from collections.abc import Callable
from importlib.metadata import entry_points

import httpx

from rootcause_mcp.adapters.lgtm.adapter import LgtmAdapter
from rootcause_mcp.common.errors import ConfigurationError
from rootcause_mcp.common.settings import AppConfig, BackendConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import TelemetryAdapter

ADAPTER_ENTRYPOINT_GROUP = 'rootcause_mcp.adapters'
AdapterBuilder = Callable[[str, BackendConfig, httpx.AsyncClient], TelemetryAdapter]


def _build_lgtm(name: str, config: BackendConfig, http_client: httpx.AsyncClient) -> TelemetryAdapter:
    return LgtmAdapter(name=name, config=config, http_client=http_client)


BUILTIN_ADAPTER_BUILDERS: dict[str, AdapterBuilder] = {
    'lgtm': _build_lgtm,
}


def discover_adapter_builders() -> dict[str, AdapterBuilder]:
    builders = dict(BUILTIN_ADAPTER_BUILDERS)
    for ep in entry_points(group=ADAPTER_ENTRYPOINT_GROUP):
        if ep.name in builders:
            continue
        loaded = ep.load()
        builders[ep.name] = loaded
    return builders


def build_configured_adapters(
    config: AppConfig,
    http_client: httpx.AsyncClient,
    *,
    extra_builders: dict[str, AdapterBuilder] | None = None,
) -> dict[str, TelemetryAdapter]:
    builders = discover_adapter_builders()
    if extra_builders:
        builders.update(extra_builders)

    instances: dict[str, TelemetryAdapter] = {}
    for backend_name, backend_cfg in config.backends.items():
        builder = builders.get(backend_cfg.type)
        if builder is None:
            available = ', '.join(sorted(builders.keys()))
            raise ConfigurationError(
                f"Unknown adapter type '{backend_cfg.type}' for backend '{backend_name}'. Available types: {available}.",
            )
        instances[backend_name] = builder(backend_name, backend_cfg, http_client)
    return instances
