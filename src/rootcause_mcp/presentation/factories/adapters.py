import httpx

from rootcause_mcp.adapters.registry import AdapterBuilder
from rootcause_mcp.common.settings import AppConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import TelemetryAdapter


def build_adapters(
    config: AppConfig,
    http_client: httpx.AsyncClient,
    *,
    extra_builders: dict[str, AdapterBuilder] | None = None,
) -> dict[str, TelemetryAdapter]:
    from rootcause_mcp.adapters.registry import build_configured_adapters

    return build_configured_adapters(config, http_client, extra_builders=extra_builders)
