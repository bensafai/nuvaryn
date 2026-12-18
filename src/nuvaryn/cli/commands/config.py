"""`nvrn config:show`: every effective setting with its source."""

from __future__ import annotations

import json

import typer

from nuvaryn.cli.main import CliState
from nuvaryn.settings import sources


def show(ctx: typer.Context) -> None:
    """Print every effective setting with the source that set it. Secrets print as **********."""
    state: CliState = ctx.obj
    loaded = state.load()
    rows = [
        {"key": key, "value": value, "source": loaded.provenance[key].describe()}
        # mode="json" renders SecretStr as ********** and Decimal as its exact string.
        for raw_key, value in sources.flatten(loaded.settings.model_dump(mode="json"))
        if (key := raw_key.replace("agents.entries.", "agents.", 1))
    ]
    if state.json:
        typer.echo(json.dumps(rows, indent=2))
        return
    for row in rows:
        typer.echo(f"{row['key']} = {json.dumps(row['value'])}  [{row['source']}]")
