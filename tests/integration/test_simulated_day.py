"""24 simulated hours of schedules and cooldowns complete in under 1 s of wall time.

An hourly schedule (24 ticks) feeds one work item with a 90-minute cooldown and the
default daily run cap, driven by the scheduler, dispatcher and worker on the test clock.
"""

from __future__ import annotations

import itertools
import time
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlEventInbox, SqlLedger
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.agents.contract import ScheduleTrigger
from nuvaryn.agents.registry import load_registry
from nuvaryn.ingestion.dispatcher import work_item_rules
from nuvaryn.ingestion.scheduler import Scheduler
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
WALL_S = 1.0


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


async def test_a_simulated_day_of_schedules_and_cooldowns_takes_under_a_second(
    runtime: Runtime,
) -> None:
    triggers = runtime.registry["triage"].contract.triggers
    schedules = [t for t in triggers if isinstance(t, ScheduleTrigger)]
    scheduler = Scheduler(SqlEventInbox(runtime.ledger, runtime.clock), schedules, runtime.clock)

    started = time.perf_counter()
    for _ in range(DAY_S // STEP_S):
        await runtime.clock.advance(STEP_S)
        await scheduler.tick_once()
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
    assert wall < WALL_S, f"simulated day took {wall:.2f}s"
