"""Scheduler loop: schedule events only, one per tick, latest tick after downtime (046)."""

from __future__ import annotations

from datetime import UTC, datetime

import anyio
import pytest

from nuvaryn.agents.contract import ScheduleTrigger
from nuvaryn.ingestion.domain.events import IncomingEvent, Stored, StoreResult
from nuvaryn.ingestion.scheduler import Scheduler
from nuvaryn.testing.clock import ControllableClock

pytestmark = pytest.mark.anyio


def _us(*args: int) -> int:
    return int(datetime(*args, tzinfo=UTC).timestamp()) * 1_000_000


class Inbox:
    def __init__(self) -> None:
        self.events: list[IncomingEvent] = []

    async def store(self, event: IncomingEvent) -> StoreResult:
        self.events.append(event)
        return Stored(len(self.events))


HOURLY = ScheduleTrigger(kind="schedule", name="hourly", cron="0 * * * *")
NIGHTLY = ScheduleTrigger(
    kind="schedule", name="nightly", cron="0 2 * * *", timezone="Europe/Berlin"
)


async def test_one_event_per_schedule_for_the_latest_due_tick() -> None:
    inbox = Inbox()
    clock = ControllableClock(_us(2026, 12, 16, 10, 30))

    await Scheduler(inbox, [HOURLY, NIGHTLY], clock).tick_once()

    by_name = {e.source_instance: e for e in inbox.events}
    assert set(by_name) == {"hourly", "nightly"}
    hourly = by_name["hourly"]
    assert (hourly.source, hourly.event_type, hourly.target_agent) == ("schedule", "hourly", None)
    assert hourly.event_time == _us(2026, 12, 16, 10)
    assert hourly.delivery_id == "hourly:2026-12-16T10:00:00Z"
    assert by_name["nightly"].event_time == _us(2026, 12, 16, 1)  # 02:00 CET


async def test_repeated_ticks_reuse_the_delivery_id() -> None:
    inbox = Inbox()
    clock = ControllableClock(_us(2026, 12, 16, 10, 30))
    scheduler = Scheduler(inbox, [HOURLY], clock)

    await scheduler.tick_once()
    await clock.advance(60)
    await scheduler.tick_once()

    assert len({e.delivery_id for e in inbox.events}) == 1


async def test_downtime_yields_only_the_most_recent_missed_tick() -> None:
    inbox = Inbox()
    clock = ControllableClock(_us(2026, 12, 16, 10, 30))
    scheduler = Scheduler(inbox, [HOURLY], clock)
    await scheduler.tick_once()
    await clock.advance(5 * 3600)

    await scheduler.tick_once()

    assert [e.event_time for e in inbox.events] == [_us(2026, 12, 16, 10), _us(2026, 12, 16, 15)]


async def test_serve_wakes_at_the_next_tick_and_stops() -> None:
    inbox = Inbox()
    clock = ControllableClock(_us(2026, 12, 16, 10, 30))
    stop = anyio.Event()

    async with anyio.create_task_group() as tg:
        tg.start_soon(Scheduler(inbox, [HOURLY], clock).serve, stop)
        await anyio.wait_all_tasks_blocked()
        await clock.advance(1800)
        await anyio.wait_all_tasks_blocked()
        stop.set()

    assert [e.event_time for e in inbox.events] == [_us(2026, 12, 16, 10), _us(2026, 12, 16, 11)]


async def test_a_failing_inbox_delays_the_tick_instead_of_ending_the_loop() -> None:
    class Flaky(Inbox):
        failures = 1

        async def store(self, event: IncomingEvent) -> StoreResult:
            if self.failures:
                self.failures -= 1
                raise ConnectionError("database restarting")
            return await super().store(event)

    inbox, stop = Flaky(), anyio.Event()
    clock = ControllableClock(_us(2026, 12, 16, 10, 30))
    with anyio.fail_after(5):
        async with anyio.create_task_group() as tg:
            tg.start_soon(Scheduler(inbox, [HOURLY], clock).serve, stop)
            await anyio.sleep(0.01)
            assert inbox.events == []
            await clock.advance(10)  # long before the next tick at 11:00
            await anyio.sleep(0.01)
            stop.set()

    assert [e.event_time for e in inbox.events] == [_us(2026, 12, 16, 10)]
