"""`nvrn executions resolve`: the operator settles an ambiguous
unsafe action that is `reconciliation_required`."""

from __future__ import annotations

from typing import Annotated

import typer

from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.cli.commands.approvals import RowId, decider, run_ledger, service
from nuvaryn.cli.errors import ExitCode, fail
from nuvaryn.cli.main import CliState
from nuvaryn.governance.ports import ExecutionView
from nuvaryn.settings import Settings
from nuvaryn.types import LedgerConflict

app = typer.Typer(help="Operate on executions.", no_args_is_help=True)


@app.command()
def resolve(
    ctx: typer.Context,
    execution_id: RowId,
    applied: Annotated[bool, typer.Option("--applied", help="The action took effect.")] = False,
    not_applied: Annotated[
        bool, typer.Option("--not-applied", help="It did not: the executor resends it.")
    ] = False,
    reason: Annotated[str | None, typer.Option("--reason")] = None,
) -> None:
    """Resolve an execution in reconciliation_required."""
    if applied == not_applied:
        fail(ExitCode.USAGE, "pass exactly one of --applied and --not-applied")
    state: CliState = ctx.obj

    async def work(ledger: SqlLedger, settings: Settings) -> ExecutionView:
        try:
            return await service(ledger, settings).resolve_reconciliation(
                execution_id, "applied" if applied else "not_applied", decider(settings), reason
            )
        except LedgerConflict:
            fail(
                ExitCode.CONFLICT,
                f"conflict: execution {execution_id} is not reconciliation_required",
            )

    view = run_ledger(state, work)
    typer.echo(f"{view.id} {view.state}")
