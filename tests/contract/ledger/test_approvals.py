"""Plan persistence, approval CAS, executions per action, operator resolution."""

from __future__ import annotations

import inspect
import re
from typing import Any

import anyio
import pytest
from sqlalchemy import select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.governance.domain.plan_hash import plan_hash
from nuvaryn.governance.ports import ApprovalConflict, DeciderIdentity, NewExecution
from nuvaryn.governance.service import LedgerApprovalService
from nuvaryn.orchestration.ports import Claimed, NewPlan, RunEndEffects, RunResult
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.types import FencedRef, LedgerConflict, NotFound

from .seed import DAY, T0, queue_run

EXPIRY = 3_600_000_000
OPERATOR = DeciderIdentity("cli", "ben")
ACTIONS: list[dict[str, Any]] = [
    {"type": "note", "params": {"text": "a"}},
    {"type": "mail", "params": {"to": "x"}},
]
HASH = plan_hash("1", ACTIONS)


def _service(ledger: SqlLedger, clock: ControllableClock) -> LedgerApprovalService:
    return LedgerApprovalService(
        ledger, clock, {"hello": {"note": "idempotent", "mail": "reconcilable"}}, max_attempts=5
    )


async def _end(
    ledger: SqlLedger, key: str, actions: list[dict[str, Any]], *, delivery: str | None = None
) -> RunEndEffects:
    """Queue, claim and end one run with a plan of `actions` (proposed, or noop when empty)."""
    await queue_run(ledger, key, worst=10, delivery=delivery)
    async with ledger.transaction() as session:
        claimed = await session.claim_next_run("w-1", T0, T0 + EXPIRY, DAY, 1_000)
    assert isinstance(claimed, Claimed)
    plan = NewPlan(
        "1", plan_hash("1", actions), len(actions), "c", {"conclusion": "c", "actions": actions}
    )
    result = RunResult(
        "proposed" if actions else "completed_noop",
        claimed.attempt_no,
        plan=plan,
        approval_expires_at=T0 + EXPIRY if actions else None,
    )
    async with ledger.transaction() as session:
        return await session.write_run_result(
            FencedRef(claimed.run.id, claimed.fencing_token), result
        )


async def _rows(ledger: SqlLedger, table: Any) -> list[Any]:
    async with ledger.engine.connect() as conn:
        return list((await conn.execute(select(table).order_by(table.c.id))).mappings())


async def test_run_end_stores_the_plan_and_a_pending_approval(ledger: SqlLedger) -> None:
    effects = await _end(ledger, "a", ACTIONS)

    [plan] = await _rows(ledger, s.plans)
    [approval] = await _rows(ledger, s.approvals)
    assert effects.plan_id == plan["id"]
    assert effects.approval_id == approval["id"]
    assert (plan["plan_hash"], plan["action_count"], plan["conclusion"]) == (HASH, 2, "c")
    assert (approval["state"], approval["expires_at"], approval["created_at"]) == (
        "pending",
        T0 + EXPIRY,
        T0,
    )


async def test_noop_run_keeps_its_plan_without_an_approval(ledger: SqlLedger) -> None:
    effects = await _end(ledger, "a", [])

    [plan] = await _rows(ledger, s.plans)
    assert (effects.plan_id, effects.approval_id, plan["action_count"]) == (plan["id"], None, 0)
    assert await _rows(ledger, s.approvals) == []


async def test_new_proposal_supersedes_older_pending_approvals_of_the_work_item(
    ledger: SqlLedger,
) -> None:
    first = await _end(ledger, "a", ACTIONS)
    other = await _end(ledger, "b", ACTIONS)  # another work item, untouched

    second = await _end(ledger, "a", ACTIONS, delivery="a-2")

    assert second.superseded_approval_ids == (first.approval_id,)
    states = {r["id"]: (r["state"], r["expired_reason"]) for r in await _rows(ledger, s.approvals)}
    assert states == {
        first.approval_id: ("expired", "superseded"),
        other.approval_id: ("pending", None),
        second.approval_id: ("pending", None),
    }
    deciders = {r["id"]: (r["decider"], r["decided_at"]) for r in await _rows(ledger, s.approvals)}
    assert deciders[first.approval_id][0] == "system"  # expiry is decided by the system
    assert deciders[first.approval_id][1] is not None
    assert deciders[other.approval_id] == (None, None)


async def test_a_newer_run_with_nothing_to_do_supersedes_the_older_approval(
    ledger: SqlLedger,
) -> None:
    first = await _end(ledger, "a", ACTIONS)

    noop = await _end(ledger, "a", [], delivery="a-2")

    assert noop.superseded_approval_ids == (first.approval_id,)
    [approval] = await _rows(ledger, s.approvals)
    assert (approval["state"], approval["expired_reason"]) == ("expired", "superseded")


async def test_a_newer_run_that_fails_leaves_the_older_approval_pending(
    ledger: SqlLedger,
) -> None:
    await _end(ledger, "a", ACTIONS)
    await queue_run(ledger, "a", worst=10, delivery="a-2")
    async with ledger.transaction() as session:
        claimed = await session.claim_next_run("w-1", T0, T0 + EXPIRY, DAY, 1_000)
    assert isinstance(claimed, Claimed)
    async with ledger.transaction() as session:
        await session.write_run_result(
            FencedRef(claimed.run.id, claimed.fencing_token),
            RunResult("failed", claimed.attempt_no, failure_reason="error"),
        )

    [approval] = await _rows(ledger, s.approvals)
    assert approval["state"] == "pending"


async def test_approve_creates_one_execution_per_action_with_random_keys(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    first = await _end(ledger, "a", ACTIONS)
    second = await _end(ledger, "b", ACTIONS)  # identical plan, different run
    service = _service(ledger, contract_clock)
    assert first.approval_id is not None
    assert second.approval_id is not None

    view = await service.decide(first.approval_id, "approve", HASH, OPERATOR, "ok")
    await service.decide(second.approval_id, "approve", HASH, OPERATOR, None)

    assert (view.state, view.decider, view.decided_at, view.plan_hash) == (
        "approved",
        "cli:ben",
        T0,
        HASH,
    )
    [approval, _] = await _rows(ledger, s.approvals)
    assert (approval["decided_plan_hash"], approval["decision_reason"]) == (HASH, "ok")
    executions = await _rows(ledger, s.executions)
    mine = [x for x in executions if x["approval_id"] == first.approval_id]
    assert [(x["action_index"], x["action_type"], x["effect_class"]) for x in mine] == [
        (0, "note", "idempotent"),
        (1, "mail", "reconcilable"),
    ]
    assert all(
        (x["state"], x["max_attempts"], x["next_retry_at"]) == ("pending", 5, T0) for x in mine
    )
    keys = [x["idempotency_key"] for x in executions]
    assert len(keys) == 4 == len(set(keys))
    assert all(re.fullmatch("[0-9a-f]{32}", k) for k in keys)
    # 128 random bits, not a uuid4 with fixed version and variant bits (122); 4 random keys all
    # matching that layout has probability 2**-24
    assert not all(k[12] == "4" and k[16] in "89ab" for k in keys)


async def test_unknown_action_type_executes_as_unsafe(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    actions: list[dict[str, Any]] = [{"type": "delete", "params": {}}]
    effects = await _end(ledger, "a", actions)
    assert effects.approval_id is not None

    await _service(ledger, contract_clock).decide(
        effects.approval_id, "approve", plan_hash("1", actions), OPERATOR, None
    )

    [execution] = await _rows(ledger, s.executions)
    assert execution["effect_class"] == "unsafe"


async def test_reject_creates_no_executions(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    effects = await _end(ledger, "a", ACTIONS)
    assert effects.approval_id is not None

    view = await _service(ledger, contract_clock).decide(
        effects.approval_id, "reject", HASH, OPERATOR, "no"
    )

    assert view.state == "rejected"
    assert await _rows(ledger, s.executions) == []


async def test_of_two_concurrent_decisions_exactly_one_wins(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    effects = await _end(ledger, "a", ACTIONS)
    approval_id = effects.approval_id
    assert approval_id is not None
    service = _service(ledger, contract_clock)
    outcomes: list[str] = []

    async def decide(decision: Any) -> None:
        try:
            await service.decide(approval_id, decision, HASH, OPERATOR, None)
            outcomes.append(decision)
        except ApprovalConflict as exc:
            outcomes.append(exc.reason)

    async with anyio.create_task_group() as tg:
        tg.start_soon(decide, "approve")
        tg.start_soon(decide, "reject")

    assert sorted(outcomes) in (["already_decided", "approve"], ["already_decided", "reject"])
    [approval] = await _rows(ledger, s.approvals)
    winner = "approved" if "approve" in outcomes else "rejected"
    assert approval["state"] == winner
    assert len(await _rows(ledger, s.executions)) == (2 if winner == "approved" else 0)


async def test_losing_session_decision_raises_ledger_conflict_and_changes_nothing(
    ledger: SqlLedger,
) -> None:
    effects = await _end(ledger, "a", ACTIONS)
    assert effects.approval_id is not None
    execution = NewExecution(0, "note", "idempotent", "0" * 32, 5)

    async with ledger.transaction() as session:
        await session.decide_approval(
            effects.approval_id, "rejected", HASH, "cli:ben", None, T0, ()
        )
    before = await _rows(ledger, s.approvals)
    with pytest.raises(LedgerConflict):
        async with ledger.transaction() as session:
            await session.decide_approval(
                effects.approval_id, "approved", HASH, "cli:eve", None, T0, (execution,)
            )

    assert await _rows(ledger, s.approvals) == before
    assert await _rows(ledger, s.executions) == []


@pytest.mark.parametrize(
    ("plan_hash_given", "advance_s", "reason"),
    [("sha256:other", 0, "plan_hash_mismatch"), (HASH, EXPIRY // 1_000_000, "expired")],
)
async def test_mismatch_and_expiry_refuse_without_writing(
    ledger: SqlLedger,
    contract_clock: ControllableClock,
    plan_hash_given: str,
    advance_s: int,
    reason: str,
) -> None:
    effects = await _end(ledger, "a", ACTIONS)
    assert effects.approval_id is not None
    await contract_clock.advance(advance_s)

    with pytest.raises(ApprovalConflict) as caught:
        await _service(ledger, contract_clock).decide(
            effects.approval_id, "approve", plan_hash_given, OPERATOR, None
        )

    assert caught.value.reason == reason
    [approval] = await _rows(ledger, s.approvals)
    assert (approval["state"], approval["decider"]) == ("pending", None)
    assert await _rows(ledger, s.executions) == []


async def test_decide_unknown_approval_is_not_found(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    with pytest.raises(NotFound):
        await _service(ledger, contract_clock).decide(99, "approve", HASH, OPERATOR, None)


def test_no_decision_path_accepts_a_subset_of_actions() -> None:
    names = set(inspect.signature(LedgerApprovalService.decide).parameters)
    assert names == {"self", "approval_id", "decision", "plan_hash", "decider", "reason"}


async def _blocked_execution(ledger: SqlLedger, clock: ControllableClock) -> int:
    effects = await _end(ledger, "a", ACTIONS)
    assert effects.approval_id is not None
    await _service(ledger, clock).decide(effects.approval_id, "approve", HASH, OPERATOR, None)
    x = s.executions
    async with ledger.engine.begin() as conn:
        execution_id = (
            await conn.execute(select(x.c.id).where(x.c.action_index == 0))
        ).scalar_one()
        await conn.execute(
            x.update().where(x.c.id == execution_id).values(state="reconciliation_required")
        )
    return execution_id


@pytest.mark.parametrize(
    ("resolution", "state"), [("applied", "succeeded"), ("not_applied", "pending")]
)
async def test_operator_resolves_reconciliation_required(
    ledger: SqlLedger, contract_clock: ControllableClock, resolution: Any, state: str
) -> None:
    execution_id = await _blocked_execution(ledger, contract_clock)
    await contract_clock.advance(10)

    view = await _service(ledger, contract_clock).resolve_reconciliation(
        execution_id, resolution, OPERATOR, "checked"
    )

    assert (view.id, view.state, view.resolution) == (execution_id, state, resolution)
    [row] = [r for r in await _rows(ledger, s.executions) if r["id"] == execution_id]
    now = T0 + 10_000_000
    assert (row["resolved_by"], row["resolved_at"], row["outcome_reason"]) == (
        "cli:ben",
        now,
        "checked",
    )
    assert row["next_retry_at"] == (now if resolution == "not_applied" else T0)


async def test_resolution_conflicts_unless_reconciliation_required(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    execution_id = await _blocked_execution(ledger, contract_clock)
    service = _service(ledger, contract_clock)
    await service.resolve_reconciliation(execution_id, "applied", OPERATOR, None)

    with pytest.raises(LedgerConflict):
        await service.resolve_reconciliation(execution_id, "not_applied", OPERATOR, None)
    with pytest.raises(NotFound):
        await service.resolve_reconciliation(99, "applied", OPERATOR, None)


async def test_every_resolution_is_kept_with_the_attempt_it_settles(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    execution_id = await _blocked_execution(ledger, contract_clock)
    service = _service(ledger, contract_clock)
    x = s.executions
    await service.resolve_reconciliation(execution_id, "not_applied", OPERATOR, "not there")
    async with ledger.engine.begin() as conn:
        await conn.execute(
            x.update()
            .where(x.c.id == execution_id)
            .values(state="reconciliation_required", attempt_count=1)
        )
    await contract_clock.advance(5)
    await service.resolve_reconciliation(
        execution_id, "applied", DeciderIdentity("api", "ops"), None
    )

    kept = [
        (r["attempt_no"], r["resolution"], r["decider"], r["reason"], r["resolved_at"])
        for r in await _rows(ledger, s.execution_resolutions)
    ]
    assert kept == [
        (0, "not_applied", "cli:ben", "not there", T0),
        (1, "applied", "api:ops", None, T0 + 5_000_000),
    ]


@pytest.mark.parametrize("state", ["reconciliation_required", "pending", "lost"])
async def test_abandon_ends_the_action_and_the_rest_of_its_plan(
    ledger: SqlLedger, contract_clock: ControllableClock, state: str
) -> None:
    execution_id = await _blocked_execution(ledger, contract_clock)
    x = s.executions
    if state != "reconciliation_required":
        values: dict[str, Any] = {"state": "pending"}
        if state == "lost":
            values = {"state": "in_progress", "lease_owner": "gone", "lease_expires_at": T0 - 1}
        async with ledger.engine.begin() as conn:
            await conn.execute(x.update().where(x.c.id == execution_id).values(**values))

    view = await _service(ledger, contract_clock).resolve_reconciliation(
        execution_id, "abandoned", OPERATOR, "outdated"
    )

    assert (view.state, view.resolution) == ("failed", "abandoned")
    rows = await _rows(ledger, s.executions)
    assert [(r["state"], r["outcome_reason"], r["lease_owner"]) for r in rows] == [
        ("failed", "abandoned by an operator: outdated", None),
        ("skipped_precondition", "earlier action abandoned", None),
    ]
    [kept] = await _rows(ledger, s.execution_resolutions)
    assert (kept["resolution"], kept["decider"]) == ("abandoned", "cli:ben")


@pytest.mark.parametrize("state", ["in_progress", "succeeded"])
async def test_a_running_or_finished_action_cannot_be_abandoned(
    ledger: SqlLedger, contract_clock: ControllableClock, state: str
) -> None:
    execution_id = await _blocked_execution(ledger, contract_clock)
    x = s.executions
    async with ledger.engine.begin() as conn:
        await conn.execute(
            x.update()
            .where(x.c.id == execution_id)
            .values(state=state, lease_owner="w", lease_expires_at=T0 + 1)
        )

    with pytest.raises(LedgerConflict):
        await _service(ledger, contract_clock).resolve_reconciliation(
            execution_id, "abandoned", OPERATOR, None
        )

    assert await _rows(ledger, s.execution_resolutions) == []
    assert [r["state"] for r in await _rows(ledger, x)] == [state, "pending"]
