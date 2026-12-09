"""ezbuy command-line interface."""

from __future__ import annotations

from importlib.metadata import version as pkg_version
from typing import Annotated

import typer
from rich.console import Console

app = typer.Typer(
    add_completion=False,
    help="ezbuy command-line client.",
)
console = Console()


@app.callback(invoke_without_command=True)
def cli(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            is_flag=True,
            help="Print the installed version and exit.",
        ),
    ] = False,
) -> None:
    if version:
        console.print(pkg_version("ezbuy"))
        raise typer.Exit()
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit()


def main() -> None:
    app()
