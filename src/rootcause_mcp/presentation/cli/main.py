from pathlib import Path
from typing import Annotated

import typer

from rootcause_mcp import __version__
from rootcause_mcp.common.errors import ConfigurationError
from rootcause_mcp.common.settings import load_app_config

app = typer.Typer(
    name='rootcause-mcp',
    help='Read-only MCP server for cross-backend production incident investigation.',
    no_args_is_help=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f'rootcause-mcp {__version__}')
        raise typer.Exit(code=0)


@app.callback(invoke_without_command=True)
def main_callback(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option('--version', '-v', callback=_version_callback, is_eager=True, help='Show version and exit.'),
    ] = False,
) -> None:
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())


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
