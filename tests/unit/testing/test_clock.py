"""Controllable clock."""

import anyio
import anyio.lowlevel

from nuvaryn.runtime.clock import SystemClock
from nuvaryn.testing.clock import ControllableClock

S = 1_000_000


async def test_advance_releases_sleepers_in_time_order() -> None:
    clock = ControllableClock(0)
    woke: list[tuple[str, int]] = []

    async def sleeper(name: str, until: int) -> None:
        await clock.sleep_until(until)
        woke.append((name, clock.now()))

    async with anyio.create_task_group() as tg:
        tg.start_soon(sleeper, "late", 10 * S)
        tg.start_soon(sleeper, "early", 3 * S)
        tg.start_soon(sleeper, "never", 100 * S)
        await anyio.lowlevel.checkpoint()
        await clock.advance(10)
        assert woke == [("early", 3 * S), ("late", 10 * S)]
        assert clock.now() == 10 * S
        tg.cancel_scope.cancel()


async def test_sleep_until_past_returns_immediately() -> None:
    clock = ControllableClock(5 * S)
    with anyio.fail_after(1):
        await clock.sleep_until(S)


async def test_system_clock_is_epoch_micros() -> None:
    clock = SystemClock()
    assert clock.now() > 1_700_000_000 * S
    with anyio.fail_after(1):
        await clock.sleep_until(clock.now() + 1000)
