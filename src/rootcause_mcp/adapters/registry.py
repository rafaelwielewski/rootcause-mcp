from collections.abc import Callable
from importlib.metadata import entry_points

import httpx

from rootcause_mcp.adapters.aws_cloudwatch.adapter import AwsCloudWatchAdapter
from rootcause_mcp.adapters.gcp_logging.adapter import GcpLoggingAdapter
from rootcause_mcp.adapters.github.adapter import GitHubAdapter
from rootcause_mcp.adapters.lgtm.adapter import LgtmAdapter
from rootcause_mcp.adapters.sentry.adapter import SentryAdapter
from rootcause_mcp.common.errors import ConfigurationError
from rootcause_mcp.common.log import logger
from rootcause_mcp.common.settings import AppConfig, BackendConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import TelemetryAdapter

ADAPTER_ENTRYPOINT_GROUP = 'rootcause_mcp.adapters'
AdapterBuilder = Callable[[str, BackendConfig, httpx.AsyncClient], TelemetryAdapter]


def _build_lgtm(name: str, config: BackendConfig, http_client: httpx.AsyncClient) -> TelemetryAdapter:
    return LgtmAdapter(name=name, config=config, http_client=http_client)


def _build_gcp_logging(name: str, config: BackendConfig, http_client: httpx.AsyncClient) -> TelemetryAdapter:
    return GcpLoggingAdapter(name=name, config=config, http_client=http_client)


def _build_sentry(name: str, config: BackendConfig, http_client: httpx.AsyncClient) -> TelemetryAdapter:
    return SentryAdapter(name=name, config=config, http_client=http_client)


def _build_aws_cloudwatch(name: str, config: BackendConfig, http_client: httpx.AsyncClient) -> TelemetryAdapter:
    return AwsCloudWatchAdapter(name=name, config=config, http_client=http_client)


def _build_github(name: str, config: BackendConfig, http_client: httpx.AsyncClient) -> TelemetryAdapter:
    return GitHubAdapter(name=name, config=config, http_client=http_client)


BUILTIN_ADAPTER_BUILDERS: dict[str, AdapterBuilder] = {
    'lgtm': _build_lgtm,
    'gcp_logging': _build_gcp_logging,
    'sentry': _build_sentry,
    'aws_cloudwatch': _build_aws_cloudwatch,
    'github': _build_github,
}


def discover_adapter_builders() -> dict[str, AdapterBuilder]:
    builders = dict(BUILTIN_ADAPTER_BUILDERS)
    for ep in entry_points(group=ADAPTER_ENTRYPOINT_GROUP):
        if ep.name in builders:
            continue
        try:
            loaded = ep.load()
        except Exception as exc:
            logger.warning("Skipping adapter plugin '%s': failed to load entry point (%s).", ep.name, exc)
            continue
        if not callable(loaded):
            logger.warning("Skipping adapter plugin '%s': entry point target is not callable.", ep.name)
            continue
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
        adapter = builder(backend_name, backend_cfg, http_client)
        if not isinstance(adapter, TelemetryAdapter):
            raise ConfigurationError(
                f"Adapter builder for type '{backend_cfg.type}' returned {type(adapter).__name__}, expected TelemetryAdapter.",
            )
        instances[backend_name] = adapter
    return instances
