"""Lifecycle hooks."""

from __future__ import annotations

import logging
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from sqlalchemy import select

from contract.ledger.seed import T0, queue_run
from integration.conftest import project  # noqa: F401  # pyright: ignore[reportUnusedImport]
from nuvaryn import hooks
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import MockExecutor
from nuvaryn.agents.registry import load_registry
from nuvaryn.ingestion.dispatcher import work_item_rules
from nuvaryn.orchestration.domain.budget import budget_day
from nuvaryn.orchestration.ports import Claimed
from nuvaryn.runtime.logging import TextFormatter
from nuvaryn.runtime.roles import ledger_engine
from nuvaryn.settings import load_settings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.runtime import Runtime, make_fake_model

PLAN: dict[str, Any] = {"conclusion": "c", "actions": [{"type": "note", "params": {"text": "x"}}]}
BAD_PLAN: dict[str, Any] = {"conclusion": "c", "actions": [{"type": "bogus", "params": {}}]}
DROPPED = hooks.EventDropped(event_id=1, outcome="dropped_unbound", reason="r")


@pytest.fixture(autouse=True)
def _clean_registry() -> Iterator[None]:
    hooks.reset()
    yield
    hooks.reset()


async def test_a_registered_hook_receives_its_payload() -> None:
    seen: list[object] = []

    @hooks.on("event_dropped")
    async def record(event: hooks.EventDropped) -> None:  # pyright: ignore[reportUnusedFunction]
        seen.append(event)

    await hooks.fire(DROPPED)
    await hooks.fire(hooks.RunFailed(run_id=1, state="failed", reason="x"))  # no handler
    assert seen == [DROPPED]


def test_unknown_hook_names_are_refused() -> None:
    with pytest.raises(ValueError, match="unknown hook"):
        hooks.on("run_started")  # pyright: ignore[reportArgumentType]


async def test_a_failing_hook_is_logged_and_the_next_one_still_runs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen: list[str] = []

    @hooks.on("event_dropped")
    async def broken(event: hooks.EventDropped) -> None:  # pyright: ignore[reportUnusedFunction]
        raise RuntimeError("boom")

    @hooks.on("event_dropped")
    async def fine(event: hooks.EventDropped) -> None:  # pyright: ignore[reportUnusedFunction]
        seen.append("fine")

    with caplog.at_level(logging.WARNING, logger="nuvaryn.hooks"):
        await hooks.fire(DROPPED)
    assert seen == ["fine"]
    assert "hook broken for event_dropped failed" in caplog.text
    assert "boom" in caplog.text


async def test_a_slow_hook_times_out_after_hooks_timeout_s(
    caplog: pytest.LogCaptureFixture,
) -> None:
    hooks.configure(None, timeout_s=0.05)

    @hooks.on("event_dropped")
    async def slow(event: hooks.EventDropped) -> None:  # pyright: ignore[reportUnusedFunction]
        await anyio.sleep(5)

    with caplog.at_level(logging.WARNING, logger="nuvaryn.hooks"), anyio.fail_after(2):
        await hooks.fire(DROPPED)
    assert "hook slow for event_dropped timed out after 0.05 s" in caplog.text


async def test_hooks_module_is_imported_and_registers_its_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "nvrn_hooks_sample.py").write_text(
        "from nuvaryn.hooks import on\n"
        "SEEN = []\n"
        "@on('event_dropped')\n"
        "async def record(event):\n"
        "    SEEN.append(event)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    hooks.configure("nvrn_hooks_sample", timeout_s=1)
    await hooks.fire(DROPPED)
    import nvrn_hooks_sample  # pyright: ignore[reportMissingImports]

    assert nvrn_hooks_sample.SEEN == [DROPPED]  # pyright: ignore[reportUnknownMemberType]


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


async def _committed(runtime: Runtime, table: Any, row_id: int) -> dict[str, Any]:
    """The row as another connection sees it: present only once its transaction committed."""
    async with runtime.ledger.engine.connect() as conn:
        row = (await conn.execute(select(table).where(table.c.id == row_id))).mappings().one()
    return dict(row)


async def test_the_seven_hooks_fire_after_their_facts_commit(runtime: Runtime) -> None:
    seen: list[str] = []

    @hooks.on("event_received")
    async def received(e: hooks.EventReceived) -> None:  # pyright: ignore[reportUnusedFunction]
        assert (await _committed(runtime, s.trigger_events, e.event_id))["source"] == e.source
        seen.append("event_received")

    @hooks.on("event_dropped")
    async def dropped(e: hooks.EventDropped) -> None:  # pyright: ignore[reportUnusedFunction]
        assert (await _committed(runtime, s.trigger_events, e.event_id))["state"] == e.outcome
        seen.append("event_dropped")

    @hooks.on("run_dispatched")
    async def dispatched(e: hooks.RunDispatched) -> None:  # pyright: ignore[reportUnusedFunction]
        assert (await _committed(runtime, s.runs, e.run_id))["agent_name"] == e.agent
        assert e.work_key.startswith("triage:manual/")
        seen.append("run_dispatched")

    @hooks.on("plan_proposed")
    async def proposed(e: hooks.PlanProposed) -> None:  # pyright: ignore[reportUnusedFunction]
        async with runtime.ledger.reader() as reader:  # its own connection
            row = await reader.get_approval(e.approval_id)
        assert (row.state, row.plan_hash, e.action_summary) == ("pending", e.plan_hash, ("note",))
        seen.append("plan_proposed")

    @hooks.on("approval_decided")
    async def decided(e: hooks.ApprovalDecided) -> None:  # pyright: ignore[reportUnusedFunction]
        assert (await _committed(runtime, s.approvals, e.approval_id))["state"] == e.decision
        assert e.decider == "cli:test"
        seen.append("approval_decided")

    @hooks.on("action_executed")
    async def executed(e: hooks.ActionExecuted) -> None:  # pyright: ignore[reportUnusedFunction]
        assert (await _committed(runtime, s.executions, e.execution_id))["state"] == e.state
        assert (e.action_type, e.state) == ("note", "succeeded")
        seen.append("action_executed")

    @hooks.on("run_failed")
    async def failed(e: hooks.RunFailed) -> None:  # pyright: ignore[reportUnusedFunction]
        assert (await _committed(runtime, s.runs, e.run_id))["state"] == e.state
        seen.append("run_failed")

    runtime.executors["triage"]["note"] = MockExecutor("note")
    await runtime.dispatch("nobody")
    await runtime.dispatch("triage", {"key": "a"})
    await runtime.drain()
    async with runtime.ledger.reader() as reader:
        [approval] = await reader.list_approvals(state="pending")
    await runtime.decide(approval.id)
    await runtime.drain()
    runtime.models["default"] = make_fake_model(runtime.settings, custom_output_args=BAD_PLAN)
    await runtime.dispatch("triage", {"key": "b"})
    await runtime.drain()

    assert sorted(set(seen)) == sorted(hooks.HOOK_NAMES)


async def test_a_failing_hook_changes_no_outcome(runtime: Runtime) -> None:
    @hooks.on("plan_proposed")
    async def broken(e: hooks.PlanProposed) -> None:  # pyright: ignore[reportUnusedFunction]
        raise RuntimeError("notification service down")

    await runtime.dispatch("triage", {"key": "a"})
    await runtime.drain()
    async with runtime.ledger.reader() as reader:
        assert len(await reader.list_approvals(state="pending")) == 1


async def test_run_failed_fires_when_recovery_exhausts_the_attempts(runtime: Runtime) -> None:
    """A run that ends `failed` through lease-expiry recovery fires `run_failed`."""
    seen: list[hooks.RunFailed] = []

    @hooks.on("run_failed")
    async def failed(e: hooks.RunFailed) -> None:  # pyright: ignore[reportUnusedFunction]
        assert (await _committed(runtime, s.runs, e.run_id))["state"] == "failed"
        seen.append(e)

    run_id = await queue_run(runtime.ledger, "lost", worst=1, max_attempts=1)
    await runtime.clock.advance((T0 - runtime.clock.now()) / 1e6)  # the seed's not_before
    now = runtime.clock.now()
    async with runtime.ledger.transaction() as session:  # a worker that then dies
        claimed = await session.claim_next_run("dead", now, now + 1, budget_day(now, "UTC"), 10**12)
    assert isinstance(claimed, Claimed)
    await runtime.clock.advance(10)

    await runtime.step()

    assert seen == [hooks.RunFailed(run_id, "failed", "attempts_exhausted")]


async def test_a_failing_dispatch_hook_logs_the_run_and_trace_id(runtime: Runtime) -> None:
    """Hook failures are logged with run ID and trace ID."""
    lines: list[str] = []
    handler = logging.Handler()
    handler.setFormatter(TextFormatter())
    handler.emit = lambda record: lines.append(handler.format(record))  # pyright: ignore[reportAttributeAccessIssue]

    @hooks.on("run_dispatched")
    async def broken(e: hooks.RunDispatched) -> None:  # pyright: ignore[reportUnusedFunction]
        raise RuntimeError("notification service down")

    logging.getLogger("nuvaryn.hooks").addHandler(handler)
    try:
        await runtime.dispatch("triage", {"key": "a"})
        await runtime.step()
    finally:
        logging.getLogger("nuvaryn.hooks").removeHandler(handler)

    async with runtime.ledger.reader() as reader:
        [run] = await reader.list_runs()
    [line] = [x for x in lines if "broken" in x]
    assert f"run_id={run.id} trace_id={run.trace_id}" in line
