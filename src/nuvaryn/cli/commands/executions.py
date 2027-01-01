"""`nvrn executions list|resolve`: the operator settles an ambiguous
action that is `reconciliation_required`, or ends a plan that must not continue."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict
from typing import Annotated

import typer

from nuvaryn import hooks
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.cli.commands.approvals import (
    Limit,
    RowId,
    decider,
    note_limit,
    printable,
    run_ledger,
    service,
)
from nuvaryn.cli.errors import ExitCode, fail
from nuvaryn.cli.main import CliState
from nuvaryn.governance.ports import ExecutionView, Resolution
from nuvaryn.orchestration.ports import ExecutionRow
from nuvaryn.settings import Settings
from nuvaryn.types import LedgerConflict

app = typer.Typer(help="Operate on executions.", no_args_is_help=True)


@app.command("list")
def list_(
    ctx: typer.Context,
    state_filter: Annotated[
        str | None, typer.Option("--state", help="reconciliation_required, pending, …")
    ] = None,
    limit: Limit = 50,
) -> None:
    """List executions, newest first. Those in reconciliation_required wait for an operator."""
    state: CliState = ctx.obj

    async def work(ledger: SqlLedger, _: Settings) -> Sequence[ExecutionRow]:
        async with ledger.reader() as reader:
            return await reader.list_executions(state=state_filter, limit=limit)

    rows = run_ledger(state, work)
    note_limit(rows, limit)
    if state.json:
        typer.echo(json.dumps([asdict(r) for r in rows]))
        return
    lines = [
        f"{r.id}\t{r.state}\t{r.action_type}\tapproval {r.approval_id}"
        f"\t{printable(r.outcome_reason)}"
        for r in rows
    ]
    typer.echo("\n".join(lines) or "no executions")


@app.command()
def resolve(
    ctx: typer.Context,
    execution_id: RowId,
    applied: Annotated[bool, typer.Option("--applied", help="The action took effect.")] = False,
    not_applied: Annotated[
        bool, typer.Option("--not-applied", help="It did not: the executor resends it.")
    ] = False,
    abandon: Annotated[
        bool, typer.Option("--abandon", help="End it and every later action of its plan.")
    ] = False,
    reason: Annotated[str | None, typer.Option("--reason")] = None,
) -> None:
    """Resolve an execution in reconciliation_required, or abandon one that is not running."""
    if applied + not_applied + abandon != 1:
        fail(ExitCode.USAGE, "pass exactly one of --applied, --not-applied and --abandon")
    resolution: Resolution = "applied" if applied else "not_applied" if not_applied else "abandoned"
    state: CliState = ctx.obj

    async def work(ledger: SqlLedger, settings: Settings) -> ExecutionView:
        # this process resolves, so it also fires `action_executed`
        hooks.configure(settings.hooks.module, timeout_s=settings.hooks.timeout_s)
        try:
            return await service(ledger, settings).resolve_reconciliation(
                execution_id, resolution, decider(settings), reason
            )
        except LedgerConflict:
            allowed = "waiting" if abandon else "reconciliation_required"
            fail(ExitCode.CONFLICT, f"conflict: execution {execution_id} is not {allowed}")

    view = run_ledger(state, work)
    typer.echo(f"{view.id} {view.state}")
