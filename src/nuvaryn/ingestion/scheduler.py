"""Scheduler loop: stores one schedule trigger event per due tick, nothing else.

No agent code runs here. The event's delivery ID derives from schedule name and tick, so a
repeated pass or a second scheduler instance hits the inbox dedup instead of adding a row. Only the
latest due tick is stored, so downtime yields at most one catch-up event per schedule.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence

import anyio

from nuvaryn.agents.ports import ScheduleTrigger
from nuvaryn.ingestion.domain.events import IncomingEvent
from nuvaryn.ingestion.domain.schedule import delivery_id, latest_due_tick, next_tick
from nuvaryn.ingestion.ports import EventInbox
from nuvaryn.orchestration.ports import Clock

_RETRY_US = 5_000_000
_log = logging.getLogger(__name__)


class Scheduler:
    def __init__(
        self, inbox: EventInbox, schedules: Sequence[ScheduleTrigger], clock: Clock
    ) -> None:
        self._inbox = inbox
        self._schedules = schedules
        self._clock = clock

    async def tick_once(self) -> None:
        now = self._clock.now()
        for schedule in self._schedules:
            tick = latest_due_tick(schedule.cron, schedule.timezone, now)
            await self._inbox.store(
                IncomingEvent(
                    source="schedule",
                    source_instance=schedule.name,
                    delivery_id=delivery_id(schedule.name, tick),
                    event_type=schedule.name,
                    actor=None,
                    event_time=tick,
                    payload={"schedule": schedule.name},
                    target_agent=None,
                    trace_id=uuid.uuid4().hex,
                )
            )

    async def serve(self, stop: anyio.Event) -> None:
        if not self._schedules:
            return
        async with anyio.create_task_group() as tg:
            tg.start_soon(_cancel_on, stop, tg.cancel_scope)
            while True:
                try:
                    await self.tick_once()
                    now = self._clock.now()
                    wake = min(next_tick(s.cron, s.timezone, now) for s in self._schedules)
                except Exception:  # e.g. a database restart: dedup makes the repeated pass safe
                    _log.exception("scheduler pass failed, retrying")
                    wake = self._clock.now() + _RETRY_US
                await self._clock.sleep_until(wake)


async def _cancel_on(stop: anyio.Event, scope: anyio.CancelScope) -> None:
    await stop.wait()
    scope.cancel()
