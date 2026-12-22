"""`EventInbox.store` deduplicates on `uq_trigger_events_source_delivery_id`."""

from __future__ import annotations

import anyio
from sqlalchemy import func, select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlEventInbox, SqlLedger
from nuvaryn.ingestion.domain.events import Duplicate, IncomingEvent, Stored, StoreResult
from nuvaryn.ingestion.domain.schedule import delivery_id
from nuvaryn.testing.clock import ControllableClock

from .seed import T0


def _event(source: str, delivery: str) -> IncomingEvent:
    return IncomingEvent(
        source=source,  # pyright: ignore[reportArgumentType]
        source_instance="github.com" if source == "github" else "",
        delivery_id=delivery,
        event_type="issues.opened" if source == "github" else "tick",
        actor=None,
        event_time=T0,
        payload={},
        target_agent=None,
        trace_id="t",
    )


async def _count(ledger: SqlLedger) -> int:
    async with ledger.transaction() as session:
        stmt = select(func.count()).select_from(s.trigger_events)
        return (await session.connection.execute(stmt)).scalar_one()


async def _store_concurrently(
    inboxes: list[SqlEventInbox], event: IncomingEvent
) -> list[StoreResult]:
    results: list[StoreResult] = []

    async def one(inbox: SqlEventInbox) -> None:
        results.append(await inbox.store(event))

    async with anyio.create_task_group() as tg:
        for inbox in inboxes:
            tg.start_soon(one, inbox)
    return results


async def test_concurrent_redeliveries_store_one_event(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    inbox = SqlEventInbox(ledger, contract_clock)
    results = await _store_concurrently([inbox] * 20, _event("github", "d-1"))

    stored = [r for r in results if isinstance(r, Stored)]
    assert len(stored) == 1
    assert all(isinstance(r, Duplicate) and r.id == stored[0].id for r in results if r != stored[0])
    assert await _count(ledger) == 1


async def test_two_scheduler_instances_insert_one_row_per_tick(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    schedulers = [SqlEventInbox(ledger, contract_clock), SqlEventInbox(ledger, contract_clock)]
    tick = _event("schedule", delivery_id("nightly", T0 - T0 % 60_000_000))

    results = await _store_concurrently(schedulers, tick)

    assert sorted(type(r).__name__ for r in results) == ["Duplicate", "Stored"]
    assert await _count(ledger) == 1


async def test_same_delivery_id_from_another_source_is_a_new_event(
    ledger: SqlLedger, contract_clock: ControllableClock
) -> None:
    inbox = SqlEventInbox(ledger, contract_clock)
    assert isinstance(await inbox.store(_event("github", "x")), Stored)
    assert isinstance(await inbox.store(_event("schedule", "x")), Stored)
    assert await _count(ledger) == 2


async def test_unpaired_surrogates_are_replaced_before_storing(ledger: SqlLedger) -> None:
    event = IncomingEvent(
        source="manual",
        source_instance="manual",
        delivery_id="d-\ud83d",
        event_type="manual",
        actor="a\ud83d",
        event_time=T0,
        payload={"key": "x\ud83d", "emoji": "\U0001f600"},
        target_agent="hello",
        trace_id="t",
    )
    inbox = SqlEventInbox(ledger, ControllableClock(T0))

    stored = await inbox.store(event)
    again = await inbox.store(event)

    assert isinstance(stored, Stored)
    assert again == Duplicate(stored.id)
    async with ledger.reader() as reader:
        row, _ = await reader.get_event(stored.id)
    assert (row.actor, row.payload) == ("a?", {"key": "x?", "emoji": "\U0001f600"})
