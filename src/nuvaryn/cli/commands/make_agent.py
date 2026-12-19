"""`nvrn make:agent NAME [--force]`."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated

import typer

from nuvaryn.cli.errors import ExitCode, fail
from nuvaryn.cli.generators.scaffold import scaffold
from nuvaryn.cli.main import CliState

NAME = re.compile(r"^[a-z][a-z0-9_]{1,62}$")  # the AgentContract name pattern


def make_agent(
    ctx: typer.Context,
    name: str,
    force: Annotated[bool, typer.Option("--force", help="Overwrite modified files.")] = False,
) -> None:
    """Scaffold an agent package, its contract and failing offline test stubs."""
    if not NAME.match(name):
        fail(ExitCode.USAGE, f"agent name {name!r} must match {NAME.pattern}")
    state: CliState = ctx.obj
    module = Path("app", "agents", f"{name}.py")
    if (state.root / module).exists():  # the package would shadow it and break its contract path
        fail(ExitCode.USAGE, f"agent name {name!r} collides with the module {module.as_posix()}")
    values = {"name": name, "Name": name.title().replace("_", "")}
    result = scaffold("agent", state.root.resolve(), values, force=force)
    for label, paths in (
        ("created", result.created),
        ("overwritten", result.overwritten),
        ("unchanged", result.unchanged),
    ):
        for path in paths:
            typer.echo(f"{label} {path}")
    for path in result.kept:
        typer.echo(f"kept modified {path} (use --force to overwrite)", err=True)
    # No [agents] header: every project already has one, and a second is a TOML error.
    typer.echo(
        f'\nTo enable it, add "{name}" to enabled in the existing [agents] table of\n'
        f"nuvaryn.toml, and append:\n\n"
        f"[agents.{name}]\n"
        f'contract = "app.agents.{name}.contract:contract"'
    )
