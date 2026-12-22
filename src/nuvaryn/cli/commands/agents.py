"""`nvrn agents:check [--schema]`: validate, start nothing."""

from __future__ import annotations

import json
from typing import Annotated

import typer

from nuvaryn.agents.contract import contract_json_schema
from nuvaryn.agents.registry import RegistryError, load_registry
from nuvaryn.cli.errors import ExitCode, fail
from nuvaryn.cli.main import CliState


def check(
    ctx: typer.Context,
    schema: Annotated[
        bool, typer.Option("--schema", help="Print the contract JSON Schema.")
    ] = False,
) -> None:
    """Validate the contract of every [agents.NAME] entry. Exit 1 with all issues."""
    if schema:
        typer.echo(json.dumps(contract_json_schema(), indent=2))
        return
    state: CliState = ctx.obj
    loaded = state.load()
    try:
        registry = load_registry(loaded.settings, loaded.provenance, include_disabled=True)
    except RegistryError as exc:
        fail(ExitCode.FAILED, str(exc))
    if state.json:
        typer.echo(json.dumps({"agents": sorted(registry)}))
    else:
        typer.echo("\n".join(f"{name}: ok" for name in registry) or "no configured agents")
