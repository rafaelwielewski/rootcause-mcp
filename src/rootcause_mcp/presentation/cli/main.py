import asyncio
from pathlib import Path
from typing import Annotated

import httpx
import typer

from rootcause_mcp import __version__
from rootcause_mcp.common.errors import ConfigurationError, RootcauseError
from rootcause_mcp.common.log import configure_stderr_logger
from rootcause_mcp.common.settings import get_runtime_settings, load_app_config
from rootcause_mcp.presentation.factories.adapters import build_adapters
from rootcause_mcp.presentation.mcp.server import create_mcp_server

app = typer.Typer(
    name='rootcause-mcp',
    help='Read-only MCP server for cross-backend production incident investigation.',
    no_args_is_help=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f'rootcause-mcp {__version__}')
        raise typer.Exit(code=0)


def _run_stdio_server(config_path: Path | None) -> None:
    settings = get_runtime_settings()
    configure_stderr_logger(settings.log_level)
    try:
        server = create_mcp_server(config_path=config_path)
    except ConfigurationError as exc:
        typer.echo(f'Configuration error: {exc.message}', err=True)
        raise typer.Exit(code=1) from exc
    server.run(transport='stdio')


@app.callback(invoke_without_command=True)
def main_callback(
    ctx: typer.Context,
    config: Annotated[
        Path | None,
        typer.Option('--config', '-c', help='Path to rootcause YAML configuration file.'),
    ] = None,
    version: Annotated[
        bool,
        typer.Option('--version', '-v', callback=_version_callback, is_eager=True, help='Show version and exit.'),
    ] = False,
) -> None:
    if ctx.invoked_subcommand is None:
        _run_stdio_server(config)


@app.command('serve')
def serve_command(
    config: Annotated[
        Path | None,
        typer.Option('--config', '-c', help='Path to rootcause YAML configuration file.'),
    ] = None,
) -> None:
    _run_stdio_server(config)


@app.command('validate-config')
def validate_config(
    config: Annotated[
        Path | None,
        typer.Option('--config', '-c', help='Path to rootcause YAML configuration file.'),
    ] = None,
) -> None:
    try:
        loaded = load_app_config(config)
    except ConfigurationError as exc:
        typer.echo(f'Configuration error: {exc.message}', err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(
        f'Configuration valid: {len(loaded.services)} service(s) across {len(loaded.backends)} backend(s).',
    )


async def _check_all_backends(config_path: Path | None) -> tuple[list[tuple[str, bool, str]], bool]:
    loaded = load_app_config(config_path)
    rows: list[tuple[str, bool, str]] = []
    all_healthy = True

    async with httpx.AsyncClient(follow_redirects=True, timeout=5.0) as client:
        adapters = build_adapters(loaded, client)
        for name, adapter in adapters.items():
            try:
                ok = await asyncio.wait_for(adapter.check_connectivity(), timeout=adapter.timeout_seconds)
                detail = f'type={adapter.backend_type} capabilities={",".join(sorted(c.value for c in adapter.capabilities))}'
                rows.append((name, ok, detail))
                if not ok:
                    all_healthy = False
            except RootcauseError as exc:
                rows.append((name, False, exc.message))
                all_healthy = False
            except Exception as exc:
                rows.append((name, False, str(exc)))
                all_healthy = False

    return rows, all_healthy


@app.command('doctor')
def doctor_command(
    config: Annotated[
        Path | None,
        typer.Option('--config', '-c', help='Path to rootcause YAML configuration file.'),
    ] = None,
) -> None:
    try:
        rows, all_healthy = asyncio.run(_check_all_backends(config))
    except ConfigurationError as exc:
        typer.echo(f'Configuration error: {exc.message}', err=True)
        raise typer.Exit(code=1) from exc

    for backend_name, ok, detail in rows:
        badge = 'OK' if ok else 'FAIL'
        typer.echo(f'[{badge}] {backend_name}: {detail}')

    if not all_healthy:
        raise typer.Exit(code=1)
