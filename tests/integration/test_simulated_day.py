"""24 simulated hours of schedules and cooldowns complete without waiting in real time.

An hourly schedule (24 ticks) feeds one work item with a 90-minute cooldown and the
default daily run cap, driven by the scheduler, dispatcher and worker on the test clock.
Waiting is the sum of the event loop timers that fired, so the result does not depend on how fast or
busy the machine is. 1 s is 42 ms per simulated hour, far below any real poll interval or backoff.
The wall limit only catches blocking calls and work that grows out of proportion.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.agents.registry import load_registry
from nuvaryn.ingestion.dispatcher import work_item_rules
from nuvaryn.settings import load_settings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.runtime import Runtime, make_fake_model

pytestmark = pytest.mark.simulated_day

MODULE = "nvrn_dispatch_sample"  # written by the `project` fixture
MANUAL = '"triggers": [{"kind": "manual"}]'
SCHEDULE = '"triggers": [{"kind": "schedule", "name": "hourly", "cron": "0 * * * *"}]'
PLAN = {"conclusion": "c", "actions": [{"type": "note", "params": {"text": "x"}}]}
DAY_S = 24 * 3600
STEP_S = 3600
COOLDOWN_S = 5400
WAITED_S = 1.0
WALL_S = 20.0


@pytest.fixture
async def runtime(project: Path) -> AsyncIterator[Runtime]:
    module = project / f"{MODULE}.py"
    module.write_text(module.read_text(encoding="utf-8").replace(MANUAL, SCHEDULE), "utf-8")
    settings = load_settings(project, profile="test").settings.override(
        dispatch__cooldown_s=COOLDOWN_S
    )
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{project / 'sim.db'}")
    await upgrade_head(engine)
    clock = ControllableClock()
    ledger = SqlLedger(engine, clock, work_item_rules=work_item_rules(settings))
    models = {"default": make_fake_model(settings, custom_output_args=PLAN)}
    try:
        yield Runtime(ledger, clock, settings, load_registry(settings), models)
    finally:
        await engine.dispose()


async def _scalars(runtime: Runtime, stmt: Any) -> list[Any]:
    async with runtime.ledger.engine.connect() as conn:
        return list((await conn.execute(stmt)).scalars())


def _record_timers(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The delay of every timer of the running loop that fires from now on. `asyncio.sleep` and
    `call_later` go through `call_at`. Timeouts that are cancelled in time never fire."""
    loop = asyncio.get_running_loop()
    call_at = loop.call_at
    fired: list[float] = []

    def recording(
        when: float, callback: Callable[..., object], *args: Any, context: Any = None
    ) -> asyncio.TimerHandle:
        delay = when - loop.time()

        def fire() -> None:
            fired.append(delay)
            callback(*args)

        return call_at(when, fire, context=context)

    monkeypatch.setattr(loop, "call_at", recording)
    return fired


async def test_a_simulated_day_of_schedules_and_cooldowns_runs_without_waiting(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    timers = _record_timers(monkeypatch)
    started = time.perf_counter()
    for _ in range(DAY_S // STEP_S):
        await runtime.clock.advance(STEP_S)
        await runtime.drain()
    wall = time.perf_counter() - started

    events = await _scalars(runtime, select(func.count()).select_from(s.trigger_events))
    starts = await _scalars(
        runtime, select(s.runs.c.started_at).where(s.runs.c.started_at.is_not(None))
    )
    gaps = [b - a for a, b in itertools.pairwise(starts)]
    per_day = Counter(start // (DAY_S * 1_000_000) for start in starts)  # UTC budget days
    assert events == [DAY_S // STEP_S]
    assert len(starts) > 1
    assert max(per_day.values()) <= runtime.settings.dispatch.daily_run_cap
    assert min(gaps) >= COOLDOWN_S * 1_000_000  # the cooldown held between every pair of runs
    assert sum(timers) < WAITED_S, f"simulated day waited {sum(timers):.2f}s of {wall:.2f}s"
    assert wall < WALL_S, f"simulated day took {wall:.2f}s"
