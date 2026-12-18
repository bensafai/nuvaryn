"""Wall clock in UTC epoch microseconds."""

from __future__ import annotations

import time

import anyio

from nuvaryn.types import Micros


class SystemClock:
    def now(self) -> Micros:
        return time.time_ns() // 1000

    async def sleep_until(self, t: Micros) -> None:
        await anyio.sleep(max(0, t - self.now()) / 1_000_000)
