"""`nvrn runs list|show` on the ledger reader."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Annotated

import typer

from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.cli.commands.approvals import RowId, note_limit, printable, run_ledger, state_text
from nuvaryn.cli.main import CliState
from nuvaryn.governance.service import effective
from nuvaryn.orchestration.ports import RunDetail, RunRow
from nuvaryn.runtime.clock import SystemClock
from nuvaryn.settings import Settings
from nuvaryn.types import Micros, nanos_to_usd

app = typer.Typer(help="Inspect runs.", no_args_is_help=True)


def _pruned(at: Micros) -> str:
    """The marker for pruned content, with its UTC date."""
    return f"[pruned {datetime.fromtimestamp(at / 1_000_000, UTC).date().isoformat()}]"


def _since(value: str | None) -> Micros | None:
    """ISO-8601 date or time to ledger microseconds. A time without offset is UTC."""
    if value is None:
        return None
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        raise typer.BadParameter(f"not an ISO-8601 date or time: {value!r}") from None
    return int((at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp() * 1_000_000)


@app.command("list")
def list_(
    ctx: typer.Context,
    state_filter: Annotated[str | None, typer.Option("--state", help="queued, proposed, …")] = None,
    agent: Annotated[str | None, typer.Option("--agent")] = None,
    work_key: Annotated[str | None, typer.Option("--work-key")] = None,
    since: Annotated[
        str | None, typer.Option("--since", help="ISO-8601 date or time, UTC unless given.")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=1000)] = 50,
) -> None:
    """List runs, newest first."""
    state: CliState = ctx.obj
    created_since = _since(since)

    async def work(ledger: SqlLedger, _: Settings) -> list[RunRow]:
        async with ledger.reader() as reader:
            rows = await reader.list_runs(
                state=state_filter,
                agent=agent,
                work_key=work_key,
                since=created_since,
                limit=limit,
            )
            return list(rows)

    rows = run_ledger(state, work)
    note_limit(rows, limit)
    if state.json:
        typer.echo(json.dumps([asdict(r) for r in rows]))
        return
    lines = [f"{r.id}\t{r.state}\t{r.agent_name}\t{r.attempt_count}\t{r.trace_id}" for r in rows]
    typer.echo("\n".join(lines) or "no runs")


@app.command()
def show(ctx: typer.Context, run_id: RowId) -> None:
    """Show a run with its events, calls, cost, plan, approval and executions."""
    state: CliState = ctx.obj

    async def work(ledger: SqlLedger, _: Settings) -> RunDetail:
        async with ledger.reader() as reader:
            detail = await reader.get_run_detail(run_id)
        if detail.approval is None:
            return detail
        return replace(detail, approval=effective(detail.approval, SystemClock().now()))

    detail = run_ledger(state, work)
    typer.echo(json.dumps(asdict(detail)) if state.json else _text(detail))


def _text(d: RunDetail) -> str:
    run = d.run
    lines = [
        f"run: {run.id} ({run.state}) agent {run.agent_name}",
        f"trace: {run.trace_id}",
        f"contract: {run.contract_version} {run.contract_hash}",
        f"failure: {printable(run.failure_reason)}",
        "history:",
        *(f"  {h.from_state or '-'} -> {h.to_state} ({printable(h.reason)})" for h in d.history),
        "events:",
        *(
            f"  {e.id} {e.source} {printable(e.event_type)} "
            + (
                json.dumps(e.payload)
                if e.content_pruned_at is None
                else _pruned(e.content_pruned_at)
            )
            for e in d.inputs
        ),
        "calls:",
        *(
            f"  {c.id} attempt {c.attempt_no} {c.provider}/{c.model} {c.state} "
            f"in {c.input_tokens} out {c.output_tokens}"
            for c in d.calls
        ),
        f"cost: ${nanos_to_usd(d.cost_nanos)}",
    ]
    if d.plan is not None:
        at = d.plan.content_pruned_at
        lines += [
            f"plan: {d.plan.plan_hash}",
            f"  {json.dumps(d.plan.content) if at is None else _pruned(at)}",
        ]
    if d.approval is not None:
        a = d.approval
        lines.append(f"approval: {a.id} {state_text(a)} by {printable(a.decider)}")
    for x in d.executions:
        e = x.execution
        lines.append(f"execution: {e.id} {e.action_type} {e.state} {printable(e.external_ref)}")
        if e.outcome_reason:
            lines.append(f"  reason: {printable(e.outcome_reason)}")
        for t in x.attempts:
            status = t.receipt.status if t.receipt else "open"
            error = f" ({printable(t.receipt.error)})" if t.receipt and t.receipt.error else ""
            lines.append(f"  attempt {t.attempt_no} {t.kind} -> {status}{error}")
        lines += [
            f"  {r.resolution} after attempt {r.attempt_no} by {printable(r.decider)}"
            f" ({printable(r.reason)})"
            for r in x.resolutions
        ]
    return "\n".join(lines)
