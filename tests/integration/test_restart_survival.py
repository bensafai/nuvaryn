"""Pending approvals, queued and blocked runs, approved-but-unexecuted plans and
`reconciliation_required` executions survive a full restart, and no runtime state lives outside
the ledger."""

from __future__ import annotations

from pathlib import Path

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import MockExecutor
from nuvaryn.governance.domain.plan_hash import plan_hash
from nuvaryn.governance.ports import Ambiguous, DeciderIdentity
from nuvaryn.governance.service import LedgerApprovalService
from nuvaryn.orchestration.ports import Blocked, Claimed, NewPlan, RunResult
from nuvaryn.runtime.roles import ledger_engine
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.types import FencedRef

from .test_executor_protocol import _approve, _loop, _rows, _settings  # pyright: ignore[reportPrivateUsage]
from .test_run_limits import T0, _contract, _queue  # pyright: ignore[reportPrivateUsage]

LEASE = T0 + 10**9
DAY = "2027-01-15"
CLI = DeciderIdentity("cli", "t")


def _files(project: Path) -> set[str]:
    """Every project file except the ledger itself."""
    return {
        str(p.relative_to(project))
        for p in project.rglob("*")
        if p.is_file() and not p.name.startswith("ledger.db")
    }


def _executors() -> list[MockExecutor]:
    """Fresh adapters: nothing an earlier process held in memory carries over."""
    return [MockExecutor("mail", effect_class="unsafe"), MockExecutor("note")]


async def _propose(ledger: SqlLedger, key: str, agent: str = "limited") -> tuple[int, str]:
    """A claimed run for `key` that ends proposed. Its approval id and plan hash."""
    await _queue(ledger, _contract().model_copy(update={"name": agent}), key)
    async with ledger.transaction() as session:
        claimed = await session.claim_next_run("w-1", T0, LEASE, DAY, 10**12)
    assert isinstance(claimed, Claimed)
    actions = [{"type": "note", "params": {"text": key}}]
    plan = NewPlan("1", plan_hash("1", actions), 1, "c", {"conclusion": "c", "actions": actions})
    result = RunResult("proposed", claimed.attempt_no, plan=plan, approval_expires_at=T0 + 10**12)
    async with ledger.transaction() as session:
        effects = await session.write_run_result(
            FencedRef(claimed.run.id, claimed.fencing_token), result
        )
    assert effects.approval_id is not None
    return effects.approval_id, plan.plan_hash


async def test_open_work_survives_a_restart_and_proceeds(project: Path) -> None:
    before = _files(project)
    clock = ControllableClock(T0)

    engine = ledger_engine(_settings(project), project)
    ledger = SqlLedger(engine, clock)
    executors = _executors()
    # plan A: the unsafe mail ends ambiguous, the note stays approved but unexecuted
    mail_id, note_id = await _approve(ledger, clock, executors)
    executors[0].send_results.append(Ambiguous("connection reset"))
    assert await _loop(ledger, clock, project, executors).run_once() == mail_id
    pending_id, pending_hash = await _propose(ledger, "b")
    await _queue(ledger, _contract(), "d")
    cap = 1_000_000_000  # the run's worst case: it fits an unused day, not this one
    async with ledger.transaction() as session:
        await session.connection.execute(s.budget_days.update().values(spent_nanos=1))
        blocked = await session.claim_next_run("w-1", T0, LEASE, DAY, cap)
    assert isinstance(blocked, Blocked)
    queued_id = await _queue(ledger, _contract(), "c")
    await engine.dispose()

    # restart: new engine, clock, adapters and services; only the ledger file is shared
    clock = ControllableClock(T0 + 10**6)
    engine = ledger_engine(_settings(project), project)
    try:
        ledger = SqlLedger(engine, clock)
        executors = _executors()
        loop = _loop(ledger, clock, project, executors)
        service = LedgerApprovalService(
            ledger, clock, {"limited": {"mail": "unsafe", "note": "idempotent"}}, max_attempts=5
        )
        async with ledger.reader() as reader:
            assert [a.id for a in await reader.list_approvals(state="pending")] == [pending_id]
        states = {r["id"]: r["state"] for r in await _rows(ledger, s.executions)}
        assert states == {mail_id: "reconciliation_required", note_id: "pending"}
        assert await loop.run_once() is None  # the note waits behind the unresolved mail

        await service.resolve_reconciliation(mail_id, "applied", CLI, "checked")
        assert await loop.run_once() == note_id
        await service.decide(pending_id, "approve", pending_hash, CLI, None)
        assert await loop.run_once() is not None
        assert await loop.run_once() is None
        assert {r["state"] for r in await _rows(ledger, s.executions)} == {"succeeded"}
        assert executors[0].sends == []  # the mail is never resent after `applied`

        claimed: list[int] = []
        for _ in range(2):
            async with ledger.transaction() as session:
                result = await session.claim_next_run("w-2", clock.now(), LEASE, DAY, 10**12)
            assert isinstance(result, Claimed)
            claimed.append(result.run.id)
        assert claimed == [blocked.run_id, queued_id]  # the blocked run keeps its place
    finally:
        await engine.dispose()

    assert _files(project) == before
