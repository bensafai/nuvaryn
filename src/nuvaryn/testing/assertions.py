"""Ledger assertion helpers for agent tests (hooks-and-test-plugin.md).

They raise `AssertionError` themselves, so they work without pytest's assertion rewriting. Every
failure names the run state, the first thing to look at when an agent test fails.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select, func, select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import MockExecutor


async def _scalar(ledger: SqlLedger, stmt: Select[Any]) -> Any:
    async with ledger.engine.connect() as conn:
        return (await conn.execute(stmt)).scalar()


async def _run_state(ledger: SqlLedger, run_id: int) -> str:
    stmt = select(s.runs.c.state, s.runs.c.failure_reason).where(s.runs.c.id == run_id)
    async with ledger.engine.connect() as conn:
        row = (await conn.execute(stmt)).one_or_none()
    if row is None:
        return f"run {run_id} does not exist"
    return f"run {run_id} is {row.state}" + (
        f" ({row.failure_reason})" if row.failure_reason else ""
    )


async def _run_states(ledger: SqlLedger) -> str:
    stmt = select(s.runs.c.id, s.runs.c.state).order_by(s.runs.c.id)
    async with ledger.engine.connect() as conn:
        rows = (await conn.execute(stmt)).all()
    return "runs: " + ", ".join(f"{r.id} {r.state}" for r in rows) if rows else "no runs"


async def assert_plan_proposed(ledger: SqlLedger, run_id: int, **match: Any) -> dict[str, Any]:
    """The run stored a plan whose top-level fields equal `match`. Its content."""
    content = await _scalar(ledger, select(s.plans.c.content).where(s.plans.c.run_id == run_id))
    if content is None:
        raise AssertionError(f"run {run_id} proposed no plan: {await _run_state(ledger, run_id)}")
    plan: dict[str, Any] = content
    wrong = [f"{k}={plan.get(k)!r}, expected {v!r}" for k, v in match.items() if plan.get(k) != v]
    if wrong:
        state = await _run_state(ledger, run_id)
        raise AssertionError(f"plan of run {run_id} differs: {'; '.join(wrong)} ({state})")
    return plan


async def assert_no_side_effects(ledger: SqlLedger, *executors: MockExecutor) -> None:
    """No execution attempt exists and no given mock executor recorded a send."""
    attempts = await _scalar(ledger, select(func.count()).select_from(s.execution_attempts))
    if attempts:
        runs = await _run_states(ledger)
        raise AssertionError(f"{attempts} execution attempt(s) recorded ({runs})")
    for executor in executors:
        if executor.sends:
            raise AssertionError(
                f"mock executor {executor.action_type!r} recorded {len(executor.sends)} send(s)"
                f" ({await _run_states(ledger)})"
            )


async def _state(ledger: SqlLedger, table: Any, row_id: int, expected: str, what: str) -> None:
    state = await _scalar(ledger, select(table.c.state).where(table.c.id == row_id))
    if state != expected:
        found = "missing" if state is None else f"is {state}"
        runs = await (_run_state(ledger, row_id) if table is s.runs else _run_states(ledger))
        raise AssertionError(f"{what} {row_id} {found}, expected {expected} ({runs})")


async def assert_run_budget_blocked(ledger: SqlLedger, run_id: int) -> None:
    await _state(ledger, s.runs, run_id, "budget_blocked", "run")


async def assert_event_coalesced(ledger: SqlLedger, event_id: int) -> None:
    await _state(ledger, s.trigger_events, event_id, "coalesced", "event")
