"""Execution state machine and fencing on every ledger backend: a stale holder writes no attempt
and no orphan receipt."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, cast

import pytest
from sqlalchemy import func, select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger, SqlLedgerSession
from nuvaryn.governance.domain.plan_hash import plan_hash
from nuvaryn.governance.ports import ClaimedExecution, Receipt
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.types import FencedRef, LedgerConflict, StaleFencingToken

from .seed import T0
from .test_approvals import (
    ACTIONS,
    HASH,
    OPERATOR,
    _end,  # pyright: ignore[reportPrivateUsage]
    _service,  # pyright: ignore[reportPrivateUsage]
)

LEASE = 60_000_000
_HASH_ONE = plan_hash("1", ACTIONS[:1])


async def _approved(ledger: SqlLedger, clock: ControllableClock) -> None:
    effects = await _end(ledger, "x", ACTIONS)
    assert effects.approval_id is not None
    await _service(ledger, clock).decide(effects.approval_id, "approve", HASH, OPERATOR, None)


async def _claim(ledger: SqlLedger, now: int = T0) -> ClaimedExecution | None:
    async with ledger.transaction() as session:
        return await session.claim_next_execution("e-1", now, now + LEASE)


async def _states(ledger: SqlLedger) -> list[str]:
    async with ledger.engine.connect() as conn:
        stmt = select(s.executions.c.state).order_by(s.executions.c.action_index)
        return list((await conn.execute(stmt)).scalars())


async def _count(ledger: SqlLedger, table: Any) -> int:
    async with ledger.engine.connect() as conn:
        return (await conn.execute(select(func.count()).select_from(table))).scalar_one()


async def test_actions_run_in_order_through_attempt_and_receipt(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    await _approved(ledger, contract_clock)
    first = await _claim(ledger)
    assert first is not None
    assert await _claim(ledger) is None  # the second waits for the first to succeed

    async with ledger.transaction() as session:
        attempt_id, attempt_no = await session.begin_attempt(first.ref, "send", T0)
    async with ledger.transaction() as session:
        await session.finish_attempt(
            first.ref, attempt_id, Receipt("success", "ext-1"), "succeeded", None, T0
        )

    assert attempt_no == 1
    assert await _states(ledger) == ["succeeded", "pending"]
    second = await _claim(ledger)
    assert second is not None
    assert second.action_type == "mail"


async def test_expired_execution_lease_is_reclaimed_with_a_new_token(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    await _approved(ledger, contract_clock)
    lost = await _claim(ledger)
    assert lost is not None

    again = await _claim(ledger, T0 + LEASE + 1)

    assert again is not None
    assert again.ref.id == lost.ref.id
    assert again.ref.fencing_token == lost.ref.fencing_token + 1


async def test_failed_precondition_skips_the_action_and_every_later_one(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    await _approved(ledger, contract_clock)
    first = await _claim(ledger)
    assert first is not None

    async with ledger.transaction() as session:
        await session.skip_precondition(first.ref, "issue closed", T0)

    assert await _states(ledger) == ["skipped_precondition", "skipped_precondition"]
    assert await _claim(ledger) is None


type Write = Callable[[SqlLedgerSession, FencedRef, int], Awaitable[object]]


async def _finish(session: SqlLedgerSession, ref: FencedRef, attempt_id: int) -> None:
    await session.finish_attempt(ref, attempt_id, Receipt("success"), "succeeded", None, T0)


async def _begin(session: SqlLedgerSession, ref: FencedRef, attempt_id: int) -> object:
    return await session.begin_attempt(ref, "send", T0)


async def _heartbeat(session: SqlLedgerSession, ref: FencedRef, attempt_id: int) -> None:
    await session.heartbeat_execution(ref, T0 + 2 * LEASE)


async def _release(session: SqlLedgerSession, ref: FencedRef, attempt_id: int) -> None:
    await session.release_execution(ref, T0)


async def _skip(session: SqlLedgerSession, ref: FencedRef, attempt_id: int) -> None:
    await session.skip_precondition(ref, "r", T0)


@pytest.mark.parametrize("write", [_begin, _finish, _heartbeat, _release, _skip])
async def test_stale_execution_token_raises_and_writes_nothing(
    ledger: SqlLedger, contract_clock: ControllableClock, write: Write
) -> None:
    await _approved(ledger, contract_clock)
    lost = await _claim(ledger)
    assert lost is not None
    async with ledger.transaction() as session:
        attempt_id, _ = await session.begin_attempt(lost.ref, "send", T0)
    current = await _claim(ledger, T0 + LEASE + 1)  # the lease expired, another holder took it
    assert current is not None

    with pytest.raises(StaleFencingToken):
        async with ledger.transaction() as session:
            await write(session, lost.ref, attempt_id)

    assert await _count(ledger, s.execution_attempts) == 1
    assert await _count(ledger, s.execution_receipts) == 0  # no orphan receipt
    assert await _states(ledger) == ["in_progress", "pending"]


async def test_retention_keeps_plans_under_a_pending_approval_or_an_open_execution(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    await _end(ledger, "noop", [])
    pending = await _end(ledger, "pending", ACTIONS)
    approved = await _end(ledger, "approved", ACTIONS)
    assert pending.approval_id is not None
    assert approved.approval_id is not None
    async with ledger.engine.begin() as conn:  # still open when the retention period is over
        await conn.execute(s.approvals.update().values(expires_at=T0 + 99 * 86_400_000_000))
    await _service(ledger, contract_clock).decide(
        approved.approval_id, "approve", HASH, OPERATOR, None
    )
    later = T0 + 31 * 86_400_000_000

    async with ledger.transaction() as session:
        first = await session.prune_content(later, 30)
    async with ledger.transaction() as session:
        second = await session.prune_content(later, 30)

    async with ledger.engine.connect() as conn:
        stmt = select(s.plans.c.content_pruned_at.is_not(None)).order_by(s.plans.c.id)
        cleared = list((await conn.execute(stmt)).scalars())
    assert cleared == [True, False, False]  # only the noop plan holds nothing
    assert first.plans == 1
    assert second.plans == 0  # idempotent


async def test_retention_clears_the_plan_of_an_expired_approval_the_sweep_has_not_marked(
    ledger: SqlLedger,
) -> None:
    pending = await _end(ledger, "a", ACTIONS)
    later = T0 + 31 * 86_400_000_000
    a = s.approvals

    async def prune(expires_at: int) -> int:
        async with ledger.engine.begin() as conn:
            await conn.execute(
                a.update().where(a.c.id == pending.approval_id).values(expires_at=expires_at)
            )
        async with ledger.transaction() as session:
            return (await session.prune_content(later, 30)).plans

    assert await prune(later + 1) == 0
    async with ledger.transaction() as session:
        assert (await session.prune_content(later + 1, 30, dry_run=True)).plans == 1
    assert await prune(later) == 1

    async with ledger.engine.connect() as conn:
        row = (await conn.execute(select(a.c.state, a.c.expired_reason))).one()
    assert tuple(row) == ("expired", "timeout")
    # a decision that read the clock just before the expiry comes too late for the cleared plan
    with pytest.raises(LedgerConflict):
        async with ledger.transaction() as session:
            await session.decide_approval(
                cast(int, pending.approval_id), "approved", HASH, "cli:x", None, later - 1, ()
            )


async def test_a_failed_action_ends_every_later_one(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    await _approved(ledger, contract_clock)
    first = await _claim(ledger)
    assert first is not None

    async with ledger.transaction() as session:
        attempt_id, _ = await session.begin_attempt(first.ref, "send", T0)
        receipt = Receipt("permanent_failure", error="gone")
        await session.finish_attempt(first.ref, attempt_id, receipt, "failed", None, T0)

    x = s.executions
    async with ledger.engine.connect() as conn:
        rows = await conn.execute(select(x.c.state, x.c.outcome_reason).order_by(x.c.action_index))
        assert [tuple(r) for r in rows] == [
            ("failed", "gone"),
            ("skipped_precondition", "earlier action failed"),
        ]


async def test_only_loaded_actions_are_claimed(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    """A disabled agent's approved plan waits unchanged and runs once the agent is back."""
    await _approved(ledger, contract_clock)

    async def claim(*actions: tuple[str, str]) -> ClaimedExecution | None:
        async with ledger.transaction() as session:
            return await session.claim_next_execution("e-1", T0, T0 + LEASE, actions=actions)

    assert await claim() is None
    assert await claim(("other", "note"), ("hello", "other")) is None
    assert await _states(ledger) == ["pending", "pending"]

    claimed = await claim(("hello", "note"))
    assert claimed is not None
    assert claimed.action_type == "note"


@pytest.mark.parametrize("end", ["succeeded", "failed"])
async def test_a_newer_plan_of_the_work_item_waits_for_the_older_one(
    ledger: SqlLedger, contract_clock: ControllableClock, end: Any
) -> None:
    service = _service(ledger, contract_clock)
    for key, delivery in (("a", "a-1"), ("a", "a-2"), ("b", "b-1")):
        effects = await _end(ledger, key, ACTIONS[:1], delivery=delivery)
        assert effects.approval_id is not None
        await service.decide(effects.approval_id, "approve", _HASH_ONE, OPERATOR, None)

    older = await _claim(ledger)
    other = await _claim(ledger)
    assert older is not None
    assert other is not None
    assert (older.ref.id, other.ref.id) == (1, 3)  # the other work item is not held up
    assert await _claim(ledger) is None

    async with ledger.transaction() as session:
        attempt_id, _ = await session.begin_attempt(older.ref, "send", T0)
        status = "success" if end == "succeeded" else "permanent_failure"
        await session.finish_attempt(older.ref, attempt_id, Receipt(status), end, None, T0)

    newer = await _claim(ledger)
    assert newer is not None
    assert newer.ref.id == 2
