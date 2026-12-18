"""Runtime settings that reach the roles the test runtime drives."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from integration.conftest import project  # noqa: F401  # pyright: ignore[reportUnusedImport]
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.agents.registry import load_registry
from nuvaryn.ingestion.dispatcher import Dispatcher, work_item_rules
from nuvaryn.runtime.roles import ledger_engine
from nuvaryn.settings import load_settings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.runtime import Runtime, make_fake_model

PLAN = {"conclusion": "c", "actions": [{"type": "note", "params": {"text": "x"}}]}


@pytest.fixture
async def runtime(project: Path) -> AsyncIterator[Runtime]:  # noqa: F811
    settings = load_settings(project, profile="test").settings
    engine = ledger_engine(settings, project)
    clock = ControllableClock()
    ledger = SqlLedger(engine, clock, work_item_rules=work_item_rules(settings))
    models = {"default": make_fake_model(settings, custom_output_args=PLAN)}
    try:
        yield Runtime(ledger, clock, settings, load_registry(settings), models)
    finally:
        await engine.dispose()


async def test_a_step_dispatches_at_most_the_configured_batch_size(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime.settings.dispatch.batch_size = 7
    batches: list[int] = []

    async def spy(self: Dispatcher, batch: int = 100) -> int:
        batches.append(batch)
        return 0

    monkeypatch.setattr(Dispatcher, "dispatch_pending", spy)
    await runtime.step()

    assert batches == [7]


async def test_a_disabled_budget_breaker_claims_a_run_past_the_daily_cap(runtime: Runtime) -> None:
    runtime.settings.budget.breaker_enabled = False
    async with runtime.ledger.engine.begin() as conn:
        await conn.execute(
            s.budget_days.insert().values(day="1970-01-01", spent_nanos=10**15, reserved_nanos=0)
        )
    await runtime.dispatch("triage", {"key": "a"})
    await runtime.drain()

    async with runtime.ledger.reader() as reader:
        [run] = await reader.list_runs()
    assert run.state == "proposed"
