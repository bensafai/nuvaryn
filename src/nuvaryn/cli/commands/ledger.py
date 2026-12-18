"""`nvrn ledger:prune [--dry-run]`: the retention job on demand."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Annotated

import typer

from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.cli.commands.approvals import run_ledger
from nuvaryn.cli.main import CliState
from nuvaryn.orchestration.housekeeping import prune as prune_content
from nuvaryn.orchestration.ports import PruneCounts
from nuvaryn.runtime.clock import SystemClock
from nuvaryn.settings import Settings


def prune(
    ctx: typer.Context,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Count what would be cleared, change nothing.")
    ] = False,
) -> None:
    """Clear event payloads, transcripts and plan content older than retention.days."""
    state: CliState = ctx.obj

    async def work(ledger: SqlLedger, settings: Settings) -> PruneCounts:
        return await prune_content(
            ledger, SystemClock().now(), settings.retention.days, dry_run=dry_run
        )

    counts = run_ledger(state, work)
    if state.json:
        typer.echo(json.dumps(asdict(counts) | {"dry_run": dry_run}))
        return
    verb = "would prune" if dry_run else "pruned"
    typer.echo(
        f"{verb}: {counts.events} events, {counts.transcripts} transcripts, {counts.plans} plans"
    )
