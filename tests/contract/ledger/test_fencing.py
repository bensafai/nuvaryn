"""Fenced writes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from sqlalchemy import func, select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger, SqlLedgerSession
from nuvaryn.orchestration.ports import RunResult
from nuvaryn.types import FencedRef, NewCallRecord, StaleFencingToken

from .seed import T0, seed_all


async def _lease(ledger: SqlLedger) -> int | None:
    async with ledger.engine.connect() as conn:
        return (await conn.execute(select(s.runs.c.lease_expires_at))).scalar_one()


async def test_stale_token_raises_and_changes_no_row(ledger: SqlLedger) -> None:
    async with ledger.engine.begin() as conn:
        await seed_all(conn)
    before = await _lease(ledger)

    with pytest.raises(StaleFencingToken):
        async with ledger.transaction() as session:
            await session.heartbeat_run(FencedRef(1, 0), T0 + 999)

    assert await _lease(ledger) == before


async def test_current_token_renews_lease(ledger: SqlLedger) -> None:
    async with ledger.engine.begin() as conn:
        await seed_all(conn)

    async with ledger.transaction() as session:
        await session.heartbeat_run(FencedRef(1, 1), T0 + 999)

    assert await _lease(ledger) == T0 + 999


async def test_fenced_write_on_non_running_run_is_stale(ledger: SqlLedger) -> None:
    async with ledger.engine.begin() as conn:
        await seed_all(conn)
        await conn.execute(s.runs.update().values(state="queued"))

    with pytest.raises(StaleFencingToken):
        async with ledger.transaction() as session:
            await session.heartbeat_run(FencedRef(1, 1), T0 + 999)


type RunWrite = Callable[[SqlLedgerSession, FencedRef], Awaitable[object]]


async def _open_call(session: SqlLedgerSession, ref: FencedRef) -> object:
    record = NewCallRecord(
        run=ref,
        attempt_no=1,
        reservation_id=1,
        kind="inference",
        role="default",
        chain_index=0,
        provider="openai",
        model="m",
        output_ceiling_tokens=1,
        input_tokens_bound=1,
        input_bound_method="utf8_bytes",
        worst_case_nanos=1,
        price_snapshot_version="v",
        price_estimated=False,
    )
    return await session.open_call_record(ref, record)


async def _end_run(session: SqlLedgerSession, ref: FencedRef) -> object:
    return await session.write_run_result(ref, RunResult("completed_noop", 1))


async def _release_run(session: SqlLedgerSession, ref: FencedRef) -> None:
    await session.release_run(ref, "shutdown")


async def _transcript(session: SqlLedgerSession, ref: FencedRef) -> None:
    await session.save_transcript(ref, b"[]")


async def _snapshot(ledger: SqlLedger) -> list[object]:
    async with ledger.engine.connect() as conn:
        run = (await conn.execute(select(s.runs))).mappings().one()
        tables = (s.call_records, s.run_transcripts, s.plans, s.run_state_history)
        counts = [
            (await conn.execute(select(func.count()).select_from(t))).scalar_one() for t in tables
        ]
    return [dict(run), *counts]


@pytest.mark.parametrize("write", [_open_call, _end_run, _release_run, _transcript])
async def test_every_fenced_run_write_refuses_a_stale_token(
    ledger: SqlLedger, write: RunWrite
) -> None:
    async with ledger.engine.begin() as conn:
        await seed_all(conn)
    before = await _snapshot(ledger)

    with pytest.raises(StaleFencingToken):
        async with ledger.transaction() as session:
            await write(session, FencedRef(1, 0))

    assert await _snapshot(ledger) == before
