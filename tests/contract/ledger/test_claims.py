"""Claim with reservation, budget block, recovery settlement."""

from __future__ import annotations

from typing import Any

import anyio
import pytest
from sqlalchemy import Select, func, select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger, SqlLedgerSession
from nuvaryn.orchestration.ports import Blocked, Claimed, LostRun, Nothing
from nuvaryn.types import (
    BudgetExceeded,
    CallActuals,
    FencedRef,
    LedgerConflict,
    NewCallRecord,
    StaleFencingToken,
)

from .seed import DAY, T0, queue_run

LEASE = 60_000_000


async def _claim(ledger: SqlLedger, cap: int, *, worker: str = "w-1", now: int = T0):
    async with ledger.transaction() as session:
        return await session.claim_next_run(worker, now, now + LEASE, DAY, cap)


async def _scalar(ledger: SqlLedger, stmt: Select[Any]) -> Any:
    async with ledger.engine.connect() as conn:
        return (await conn.execute(stmt)).scalar_one()


async def _day(ledger: SqlLedger) -> tuple[int, int]:
    d = s.budget_days
    async with ledger.engine.connect() as conn:
        row = (await conn.execute(select(d.c.spent_nanos, d.c.reserved_nanos))).one_or_none()
    return (0, 0) if row is None else (row.spent_nanos, row.reserved_nanos)


async def _spend(ledger: SqlLedger, nanos: int) -> None:
    async with ledger.transaction() as session:
        await session.connection.execute(
            s.budget_days.insert().values(day=DAY, spent_nanos=nanos, reserved_nanos=0)
        )


def _record(ref: FencedRef, reservation_id: int, worst: int) -> NewCallRecord:
    return NewCallRecord(
        run=ref,
        attempt_no=ref.fencing_token,
        reservation_id=reservation_id,
        kind="inference",
        role="default",
        chain_index=0,
        provider="test",
        model="test",
        output_ceiling_tokens=100,
        input_tokens_bound=10,
        input_bound_method="utf8_bytes",
        worst_case_nanos=worst,
        price_snapshot_version="v",
        price_estimated=False,
    )


async def test_claim_reserves_and_starts_the_run_in_one_transaction(ledger: SqlLedger) -> None:
    run_id = await queue_run(ledger, "a", worst=40)

    claimed = await _claim(ledger, cap=100)

    assert isinstance(claimed, Claimed)
    assert (claimed.run.id, claimed.attempt_no, claimed.fencing_token) == (run_id, 1, 1)
    assert claimed.run.state == "running"
    assert claimed.run.lease_owner == "w-1"
    assert claimed.run.lease_expires_at == T0 + LEASE
    assert claimed.run.started_at == T0
    assert claimed.run.input_version == 1
    assert [e.delivery_id for e in claimed.inputs] == ["a"]
    assert await _day(ledger) == (0, 40)
    r = s.budget_reservations
    assert (
        await _scalar(ledger, select(r.c.state).where(r.c.id == claimed.reservation_id)) == "held"
    )
    assert await _scalar(ledger, select(func.count()).select_from(s.run_inputs)) == 1
    w = s.work_items
    assert await _scalar(ledger, select(w.c.last_run_started_at)) == T0
    h = s.run_state_history
    assert (
        await _scalar(ledger, select(h.c.to_state).where(h.c.from_state == "queued")) == "running"
    )


async def test_nothing_when_no_run_is_claimable(ledger: SqlLedger) -> None:
    assert isinstance(await _claim(ledger, cap=100), Nothing)
    await queue_run(ledger, "a", worst=40)
    assert isinstance(await _claim(ledger, cap=100, now=T0 - 1), Nothing)  # not_before in future


async def test_refused_reservation_blocks_the_run(ledger: SqlLedger) -> None:
    await _spend(ledger, 50)
    run_id = await queue_run(ledger, "a", worst=60)

    assert await _claim(ledger, cap=100) == Blocked(run_id)

    r = s.runs
    async with ledger.engine.connect() as conn:
        row = (await conn.execute(select(r.c.state, r.c.blocked_day, r.c.attempt_count))).one()
    assert tuple(row) == ("budget_blocked", DAY, 0)
    assert await _day(ledger) == (50, 0)
    assert await _scalar(ledger, select(func.count()).select_from(s.budget_reservations)) == 0


async def test_blocked_run_is_claimed_once_budget_frees_with_both_transitions(
    ledger: SqlLedger,
) -> None:
    await _spend(ledger, 50)
    run_id = await queue_run(ledger, "a", worst=60)
    await _claim(ledger, cap=100)
    assert await _claim(ledger, cap=100) == Blocked(run_id)  # refused retry writes nothing

    claimed = await _claim(ledger, cap=200)

    assert isinstance(claimed, Claimed)
    h = s.run_state_history
    async with ledger.engine.connect() as conn:
        rows = (await conn.execute(select(h.c.from_state, h.c.to_state).order_by(h.c.id))).all()
    assert [tuple(x) for x in rows] == [
        (None, "queued"),
        ("queued", "budget_blocked"),
        ("budget_blocked", "queued"),
        ("queued", "running"),
    ]


async def test_claim_order_is_strict_fifo(ledger: SqlLedger) -> None:
    await _spend(ledger, 50)
    big = await queue_run(ledger, "big", worst=60)
    await queue_run(ledger, "small", worst=10)

    assert await _claim(ledger, cap=100) == Blocked(big)
    assert await _claim(ledger, cap=100) == Blocked(big)  # the smaller later run is not claimed


async def test_a_run_no_budget_day_can_admit_fails_and_frees_the_queue(ledger: SqlLedger) -> None:
    big = await queue_run(ledger, "big", worst=140)
    small = await queue_run(ledger, "small", worst=10)

    assert await _claim(ledger, cap=100) == LostRun(big, "worst_case_exceeds_daily_cap")
    claimed = await _claim(ledger, cap=100)
    assert isinstance(claimed, Claimed)
    assert claimed.run.id == small

    r = s.runs
    async with ledger.engine.connect() as conn:
        row = (await conn.execute(select(r.c.state, r.c.failure_reason).where(r.c.id == big))).one()
    assert tuple(row) == ("failed_limit", "worst_case_exceeds_daily_cap")
    async with ledger.transaction() as session:
        assert await session.catch_up_runs(10) == []  # its input counts as processed


async def test_a_blocked_run_fails_once_the_cap_drops_below_its_worst_case(
    ledger: SqlLedger,
) -> None:
    await _spend(ledger, 50)
    run_id = await queue_run(ledger, "a", worst=60)
    assert await _claim(ledger, cap=100) == Blocked(run_id)

    assert await _claim(ledger, cap=55) == LostRun(run_id, "worst_case_exceeds_daily_cap")


async def test_reservation_rolls_back_with_the_claim_transaction(ledger: SqlLedger) -> None:
    await queue_run(ledger, "a", worst=40)

    async def crash() -> None:
        async with ledger.transaction() as session:
            await session.claim_next_run("w-1", T0, T0 + LEASE, DAY, 100)
            raise RuntimeError("crash before commit")

    with pytest.raises(RuntimeError):
        await crash()

    assert await _day(ledger) == (0, 0)
    assert await _scalar(ledger, select(s.runs.c.state)) == "queued"


async def test_ten_concurrent_claims_never_exceed_the_cap(ledger: SqlLedger) -> None:
    for i in range(10):
        await queue_run(ledger, f"r{i}", worst=30)
    results: list[object] = []

    async def claim(i: int) -> None:
        results.append(await _claim(ledger, cap=100, worker=f"w-{i}"))

    async with anyio.create_task_group() as tg:
        for i in range(10):
            tg.start_soon(claim, i)

    assert sum(isinstance(r, Claimed) for r in results) == 3
    spent, reserved = await _day(ledger)
    assert spent + reserved <= 100


async def test_reservation_is_unique_per_run_attempt(ledger: SqlLedger) -> None:
    await queue_run(ledger, "a", worst=40)
    claimed = await _claim(ledger, cap=100)
    assert isinstance(claimed, Claimed)

    with pytest.raises(LedgerConflict):
        async with ledger.transaction() as session:
            await session.connection.execute(
                s.budget_reservations.insert().values(
                    run_id=claimed.run.id, attempt_no=1, day=DAY, reserved_nanos=1, state="held"
                )
            )


async def test_call_record_admission_counts_open_records_at_worst_case(ledger: SqlLedger) -> None:
    await queue_run(ledger, "a", worst=100)
    c = await _claim(ledger, cap=1_000)
    assert isinstance(c, Claimed)
    ref = FencedRef(c.run.id, c.fencing_token)

    async with ledger.transaction() as session:
        first = await session.open_call_record(ref, _record(ref, c.reservation_id, 60))
        await session.close_call_record(first, CallActuals("test", "test", 5, 5, actual_nanos=30))
        await session.open_call_record(ref, _record(ref, c.reservation_id, 50))
    with pytest.raises(BudgetExceeded):
        async with ledger.transaction() as session:
            await session.open_call_record(ref, _record(ref, c.reservation_id, 21))
    with pytest.raises(StaleFencingToken):
        async with ledger.transaction() as session:
            await session.open_call_record(
                FencedRef(c.run.id, 0), _record(ref, c.reservation_id, 1)
            )


async def test_closing_a_closed_record_conflicts(ledger: SqlLedger) -> None:
    await queue_run(ledger, "a", worst=100)
    c = await _claim(ledger, cap=1_000)
    assert isinstance(c, Claimed)
    ref = FencedRef(c.run.id, c.fencing_token)
    async with ledger.transaction() as session:
        call = await session.open_call_record(ref, _record(ref, c.reservation_id, 60))
        await session.close_call_record(call, CallActuals(actual_nanos=1))
    with pytest.raises(LedgerConflict):
        async with ledger.transaction() as session:
            await session.close_call_record(call, CallActuals(actual_nanos=1))


async def test_a_stale_holder_cannot_close_its_call_record(ledger: SqlLedger) -> None:
    await queue_run(ledger, "a", worst=100)
    c = await _claim(ledger, cap=1_000)
    assert isinstance(c, Claimed)
    ref = FencedRef(c.run.id, c.fencing_token)
    async with ledger.transaction() as session:
        call = await session.open_call_record(ref, _record(ref, c.reservation_id, 60))
    async with ledger.transaction() as session:
        await session.recover_expired_runs(T0 + LEASE + 1, 10)
    assert isinstance(await _claim(ledger, cap=1_000), Claimed)  # running again, newer token

    with pytest.raises(StaleFencingToken):
        async with ledger.transaction() as session:
            await session.close_call_record(call, CallActuals(actual_nanos=1))

    c_ = s.call_records.c
    async with ledger.engine.connect() as conn:
        row = (await conn.execute(select(c_.state, c_.actual_nanos).where(c_.id == call))).one()
    assert tuple(row) == ("open", None)


async def test_lost_attempt_settles_actual_plus_open_worst_case_and_requeues(
    ledger: SqlLedger,
) -> None:
    await queue_run(ledger, "a", worst=100)
    c = await _claim(ledger, cap=1_000)
    assert isinstance(c, Claimed)
    ref = FencedRef(c.run.id, c.fencing_token)
    async with ledger.transaction() as session:
        done = await session.open_call_record(ref, _record(ref, c.reservation_id, 40))
        await session.close_call_record(done, CallActuals("test", "test", 1, 1, actual_nanos=15))
        await session.open_call_record(ref, _record(ref, c.reservation_id, 30))  # crash mid-call

    async with ledger.transaction() as session:
        assert await session.recover_expired_runs(T0 + LEASE + 1, 10) == [LostRun(c.run.id, None)]

    assert await _day(ledger) == (45, 0)
    assert await _scalar(ledger, select(s.runs.c.state)) == "queued"
    r = s.budget_reservations
    async with ledger.engine.connect() as conn:
        row = (await conn.execute(select(r.c.state, r.c.settled_nanos))).one()
        basis = (await conn.execute(select(s.spend_entries.c.basis).order_by("id"))).scalars()
        assert list(basis) == ["actual", "open_worst_case"]
    assert tuple(row) == ("settled", 45)
    # the requeued run is claimable again as attempt 2 with a new token
    again = await _claim(ledger, cap=1_000, now=T0 + LEASE + 1)
    assert isinstance(again, Claimed)
    assert (again.attempt_no, again.fencing_token) == (2, 2)


async def test_a_reclaim_keeps_the_cooldown_anchor_at_the_first_claim(ledger: SqlLedger) -> None:
    await queue_run(ledger, "a", worst=100)
    assert isinstance(await _claim(ledger, cap=1_000), Claimed)
    async with ledger.transaction() as session:
        await session.recover_expired_runs(T0 + LEASE + 1, 10)

    assert isinstance(await _claim(ledger, cap=1_000, now=T0 + LEASE + 1), Claimed)

    # cooldown counts from the run's first start, not from a retry
    assert await _scalar(ledger, select(s.work_items.c.last_run_started_at)) == T0


async def test_lost_last_attempt_fails_as_attempts_exhausted(ledger: SqlLedger) -> None:
    await queue_run(ledger, "a", worst=100, max_attempts=1)
    c = await _claim(ledger, cap=1_000)
    assert isinstance(c, Claimed)

    async with ledger.transaction() as session:
        lost = await session.recover_expired_runs(T0 + LEASE + 1, 10)
        assert lost == [LostRun(c.run.id, "attempts_exhausted")]

    r = s.runs
    async with ledger.engine.connect() as conn:
        row = (await conn.execute(select(r.c.state, r.c.failure_reason))).one()
    assert tuple(row) == ("failed", "attempts_exhausted")
    assert await _day(ledger) == (0, 0)
    async with ledger.transaction() as session:
        assert await session.catch_up_runs(10) == []  # no fresh attempts for the same input


async def test_an_event_after_the_lost_input_still_gets_a_run(ledger: SqlLedger) -> None:
    await queue_run(ledger, "a", worst=100, max_attempts=1)
    c = await _claim(ledger, cap=1_000)
    assert isinstance(c, Claimed)
    async with ledger.transaction() as session:
        await session.bump_pending_version(c.run.work_item_id)
        await session.recover_expired_runs(T0 + LEASE + 1, 10)

    async with ledger.transaction() as session:
        assert len(await session.catch_up_runs(10)) == 1


async def test_unexpired_lease_is_not_recovered(ledger: SqlLedger) -> None:
    await queue_run(ledger, "a", worst=100)
    await _claim(ledger, cap=1_000)
    async with ledger.transaction() as session:
        assert await session.recover_expired_runs(T0 + LEASE, 10) == []


async def test_parallel_claims_take_each_run_once(ledger: SqlLedger) -> None:
    for n in range(8):
        await queue_run(ledger, f"p{n}", worst=1)
    claimed: list[int] = []

    async def worker(name: str) -> None:
        while isinstance(result := await _claim(ledger, cap=100, worker=name), Claimed):
            claimed.append(result.run.id)

    with anyio.fail_after(30):
        async with anyio.create_task_group() as tg:
            for w in range(4):
                tg.start_soon(worker, f"w-{w}")

    assert len(claimed) == 8
    assert len(set(claimed)) == 8


def _concurrent_write_during_reserve(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, Any], *, reserved: bool
) -> None:
    """Change the selected run between the read and the claim write, as a racing worker would."""
    original = SqlLedgerSession._reserve  # pyright: ignore[reportPrivateUsage]

    async def racing(self: SqlLedgerSession, day: Any, worst: Any, cap: Any) -> bool:
        await original(self, day, worst, cap)
        await self._conn.execute(s.runs.update().values(**values))  # pyright: ignore[reportPrivateUsage]
        return reserved

    monkeypatch.setattr(SqlLedgerSession, "_reserve", racing)


async def test_claim_write_is_fenced_on_the_token_it_read(
    ledger: SqlLedger, monkeypatch: pytest.MonkeyPatch
) -> None:
    await queue_run(ledger, "a", worst=10)
    _concurrent_write_during_reserve(
        monkeypatch, {"fencing_token": s.runs.c.fencing_token + 1}, reserved=True
    )

    with pytest.raises(LedgerConflict):
        await _claim(ledger, 1_000)


async def test_budget_block_write_conflicts_when_the_run_left_queued(
    ledger: SqlLedger, monkeypatch: pytest.MonkeyPatch
) -> None:
    await queue_run(ledger, "a", worst=10)
    _concurrent_write_during_reserve(monkeypatch, {"state": "running"}, reserved=False)

    with pytest.raises(LedgerConflict):
        await _claim(ledger, 1_000)
