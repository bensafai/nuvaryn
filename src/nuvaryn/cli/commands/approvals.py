"""`nvrn approvals list|show|approve|reject`.

The CLI decides through the same `LedgerApprovalService` as the control API.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import anyio
import typer

from nuvaryn import hooks
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.agents.registry import RegistryError, declared_effect_classes
from nuvaryn.cli.errors import ExitCode, fail
from nuvaryn.cli.main import CliState
from nuvaryn.governance.domain.execution_policy import EffectClass
from nuvaryn.governance.ports import ApprovalConflict, DeciderIdentity
from nuvaryn.governance.service import LedgerApprovalService, effective
from nuvaryn.orchestration.ports import ApprovalRow
from nuvaryn.runtime.clock import SystemClock
from nuvaryn.runtime.roles import PendingMigrations, ledger_engine, require_current_schema
from nuvaryn.settings import Settings
from nuvaryn.types import Micros, NotFound, bigint

app = typer.Typer(help="Inspect and decide approvals.", no_args_is_help=True)


def _row_id(value: int) -> int:
    try:
        return bigint(value)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None


RowId = Annotated[int, typer.Argument(callback=_row_id)]


def run_ledger[T](state: CliState, work: Callable[[SqlLedger, Settings], Awaitable[T]]) -> T:
    """Runs `work` on the ledger of the project; maps ledger errors to exit codes."""
    settings = state.load().settings

    async def _run() -> T:
        engine = ledger_engine(settings, state.root.resolve())
        try:
            await require_current_schema(engine)
            return await work(SqlLedger(engine, SystemClock()), settings)
        finally:
            await engine.dispose()

    try:
        return anyio.run(_run)
    except PendingMigrations as exc:
        fail(ExitCode.PENDING_MIGRATIONS, str(exc))
    except NotFound as exc:
        fail(ExitCode.NOT_FOUND, f"not found: {exc}")
    except ApprovalConflict as exc:
        fail(ExitCode.CONFLICT, f"conflict: {exc}")


def decider(settings: Settings) -> DeciderIdentity:
    if not settings.cli.operator_identity:
        fail(ExitCode.SETTINGS_INVALID, "no OS user name to record: set cli.operator_identity")
    return DeciderIdentity("cli", settings.cli.operator_identity)


def service(
    ledger: SqlLedger,
    settings: Settings,
    effect_classes: Mapping[str, Mapping[str, EffectClass]] | None = None,
) -> LedgerApprovalService:
    return LedgerApprovalService(
        ledger, SystemClock(), effect_classes or {}, max_attempts=settings.executor.max_attempts
    )


def printable(text: str | None) -> str:
    """Untrusted TEXT for a terminal, `-` when unset. Line breaks, escape sequences and invisible
    characters are shown escaped, so they cannot hide or fake what an approver reads."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text or "-")


def _time(t: Micros | None) -> str:
    return "-" if t is None else datetime.fromtimestamp(t / 1_000_000, UTC).isoformat()


def note_limit(rows: Sequence[object], limit: int) -> None:
    if len(rows) == limit:
        typer.echo(f"showing the newest {limit}, there may be more: raise --limit", err=True)


Limit = Annotated[int, typer.Option("--limit", min=1, max=1000)]


def state_text(row: ApprovalRow) -> str:
    return f"{row.state}: {row.expired_reason}" if row.expired_reason else row.state


def _echo(state: CliState, data: Any, text: str) -> None:
    typer.echo(json.dumps(data, default=str) if state.json else text)


@app.command("list")
def list_(
    ctx: typer.Context,
    state_filter: Annotated[
        str | None, typer.Option("--state", help="pending, approved, …")
    ] = None,
    agent: Annotated[str | None, typer.Option("--agent")] = None,
    limit: Limit = 50,
) -> None:
    """List approvals, newest first."""
    state: CliState = ctx.obj

    now = SystemClock().now()

    async def work(ledger: SqlLedger, _: Settings) -> list[ApprovalRow]:
        async with ledger.reader() as reader:
            rows = await reader.list_approvals(
                state=state_filter, agent=agent, limit=limit, now=now
            )
        return [effective(r, now) for r in rows]

    rows = run_ledger(state, work)
    note_limit(rows, limit)
    lines = [
        f"{r.id}\t{r.state}\t{r.agent_name}\t{printable(r.work_key)}\t{r.plan_hash}"
        f"\t{_time(r.expires_at)}"
        for r in rows
    ]
    data = [
        {k: getattr(r, k) for k in ("id", "state", "agent_name", "work_key", "plan_hash")}
        | {"expires_at": r.expires_at}
        for r in rows
    ]
    _echo(state, data, "\n".join(lines) or "no approvals")


@app.command()
def show(ctx: typer.Context, approval_id: RowId) -> None:
    """Show the plan, its actions and the plan hash to approve."""
    state: CliState = ctx.obj

    async def work(ledger: SqlLedger, _: Settings) -> ApprovalRow:
        async with ledger.reader() as reader:
            return effective(await reader.get_approval(approval_id), SystemClock().now())

    row = run_ledger(state, work)
    content = row.content or {}
    text = "\n".join(
        [
            f"approval: {row.id} ({state_text(row)})",
            f"agent: {row.agent_name}",
            f"work-key: {printable(row.work_key)}",
            f"run: {row.run_id}",
            f"expires: {_time(row.expires_at)}",
            f"decider: {printable(row.decider)}",
            f"conclusion: {printable(row.conclusion)}",
            "actions:",
            json.dumps(content.get("actions", "[pruned]"), indent=2, default=str),
            f"plan-hash: {row.plan_hash}",
        ]
    )
    _echo(state, asdict(row), text)


def _decide(
    ctx: typer.Context,
    approval_id: int,
    decision: Literal["approve", "reject"],
    plan_hash: str,
    reason: str | None,
) -> None:
    state: CliState = ctx.obj

    async def work(ledger: SqlLedger, settings: Settings) -> str:
        classes: dict[str, dict[str, EffectClass]] = {}
        if decision == "approve":
            async with ledger.reader() as reader:
                agent = (await reader.get_approval(approval_id)).agent_name
            try:
                classes = {agent: declared_effect_classes(settings, agent)}
            except RegistryError as exc:
                fail(ExitCode.FAILED, str(exc))
        # this process decides, so it also fires `approval_decided`
        hooks.configure(settings.hooks.module, timeout_s=settings.hooks.timeout_s)
        view = await service(ledger, settings, classes).decide(
            approval_id, decision, plan_hash, decider(settings), reason
        )
        return view.state

    result = run_ledger(state, work)
    _echo(state, {"id": approval_id, "state": result}, f"{approval_id} {result}")


@app.command()
def approve(
    ctx: typer.Context,
    approval_id: RowId,
    plan_hash: Annotated[str, typer.Option("--plan-hash", help="As printed by `show`.")],
    reason: Annotated[str | None, typer.Option("--reason")] = None,
) -> None:
    """Approve the whole plan. The plan hash must match the stored plan."""
    _decide(ctx, approval_id, "approve", plan_hash, reason)


@app.command()
def reject(
    ctx: typer.Context,
    approval_id: RowId,
    plan_hash: Annotated[str, typer.Option("--plan-hash", help="As printed by `show`.")],
    reason: Annotated[str | None, typer.Option("--reason")] = None,
) -> None:
    """Reject the whole plan."""
    _decide(ctx, approval_id, "reject", plan_hash, reason)
