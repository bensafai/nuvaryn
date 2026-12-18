"""Controllable clock for tests. Time moves only through `advance`."""

from __future__ import annotations

import heapq
import itertools

import anyio
from anyio.lowlevel import checkpoint

from nuvaryn.types import Micros


class ControllableClock:
    def __init__(self, start: Micros = 0) -> None:
        self._now = start
        self._seq = itertools.count()
        self._sleepers: list[tuple[Micros, int, anyio.Event]] = []

    def now(self) -> Micros:
        return self._now

    async def sleep_until(self, t: Micros) -> None:
        if t <= self._now:
            await checkpoint()
            return
        event = anyio.Event()
        heapq.heappush(self._sleepers, (t, next(self._seq), event))
        await event.wait()

    async def advance(self, seconds: float) -> None:
        """Move time forward, waking sleepers in deadline order with the clock at each deadline."""
        target = self._now + round(seconds * 1_000_000)
        while self._sleepers and self._sleepers[0][0] <= target:
            deadline, _, event = heapq.heappop(self._sleepers)
            self._now = max(self._now, deadline)
            event.set()
            # Let the woken task run until it blocks again before the clock moves on.
            await anyio.wait_all_tasks_blocked()
        self._now = target
