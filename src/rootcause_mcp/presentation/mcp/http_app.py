from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from rootcause_mcp import __version__
from rootcause_mcp.adapters.registry import AdapterBuilder
from rootcause_mcp.common.log import logger
from rootcause_mcp.common.settings import AppConfig, load_app_config
from rootcause_mcp.presentation.mcp.auth import build_auth_components, build_transport_security
from rootcause_mcp.presentation.mcp.server import create_mcp_server


async def _healthz(_request: Request) -> JSONResponse:
    return JSONResponse(
        {
            'status': 'ok',
            'service': 'rootcause-mcp',
            'version': __version__,
        },
    )


def create_streamable_http_app(
    *,
    config: AppConfig | None = None,
    config_path: Path | str | None = None,
    host: str = '127.0.0.1',
    path: str = '/mcp',
    stateless: bool = True,
    http_client: httpx.AsyncClient | None = None,
    auth_http_client: httpx.AsyncClient | None = None,
    extra_builders: dict[str, AdapterBuilder] | None = None,
) -> Starlette:
    resolved_config = config if config is not None else load_app_config(config_path)
    auth_settings, token_verifier = build_auth_components(resolved_config.auth, http_client=auth_http_client)

    if auth_settings is None and host not in ('127.0.0.1', 'localhost', '::1'):
        logger.warning(
            "Starting Streamable HTTP server on non-loopback host '%s' with auth.mode='none'. "
            'Configure auth.mode (static_bearer, oauth_introspection, or jwt_jwks) for remote deployments.',
            host,
        )

    mcp_server = create_mcp_server(
        config=resolved_config,
        http_client=http_client,
        extra_builders=extra_builders,
        auth=auth_settings,
        token_verifier=token_verifier,
    )
    transport_security = build_transport_security(resolved_config.auth, host=host)
    app = mcp_server.streamable_http_app(
        streamable_http_path=path,
        stateless_http=stateless,
        transport_security=transport_security,
        host=host,
    )
    # Expose lightweight unauthenticated liveness endpoint for Cloud Run / Kubernetes / ECS health probes.
    app.routes.insert(0, Route('/healthz', _healthz, methods=['GET']))
    return app
