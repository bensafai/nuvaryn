"""`nvrn runs list|show` and `GET /api/v1/runs/{id}`."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import update

from integration.conftest import project, run_cli  # noqa: F401  # pyright: ignore[reportUnusedImport]
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import MockExecutor
from nuvaryn.agents.registry import load_registry
from nuvaryn.api.app import create_app
from nuvaryn.ingestion.dispatcher import work_item_rules
from nuvaryn.runtime.roles import ledger_engine
from nuvaryn.settings import load_settings
from nuvaryn.settings.models import ApiSettings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.runtime import Runtime, make_fake_model

PLAN: dict[str, Any] = {"conclusion": "c", "actions": [{"type": "note", "params": {"text": "x"}}]}
BAD_PLAN: dict[str, Any] = {"conclusion": "c", "actions": [{"type": "bogus", "params": {}}]}
PRUNED_AT = 123
CUTOFF = 1_767_225_600_000_000  # 2026-01-01T00:00:00Z in microseconds
CUTOFF_ISO = "2026-01-01T00:00:00+00:00"
DETAIL_KEYS = {"run", "history", "inputs", "calls", "cost_nanos", "plan", "approval", "executions"}


@pytest.fixture
async def runtime(project: Path) -> AsyncIterator[Runtime]:  # noqa: F811
    settings = load_settings(project, profile="dev").settings
    tokens = {"viewer": {"scope": "read", "values": ["r-1"]}}
    settings = settings.model_copy(
        update={"api": ApiSettings.model_validate(settings.api.model_dump() | {"tokens": tokens})}
    )
    engine = ledger_engine(settings, project)
    clock = ControllableClock()
    ledger = SqlLedger(engine, clock, work_item_rules=work_item_rules(settings))
    models = {"default": make_fake_model(settings, custom_output_args=PLAN)}
    try:
        yield Runtime(ledger, clock, settings, load_registry(settings), models)
    finally:
        await engine.dispose()


async def _flow(runtime: Runtime) -> tuple[int, int]:
    """Run a: proposed, approved and executed. Run b: failed on an invalid plan. Their run ids."""
    runtime.executors["triage"]["note"] = MockExecutor("note")
    await runtime.dispatch("triage", {"key": "a"})
    await runtime.drain()
    async with runtime.ledger.reader() as reader:
        [approval] = await reader.list_approvals(state="pending")
    await runtime.decide(approval.id)
    await runtime.drain()
    runtime.models["default"] = make_fake_model(runtime.settings, custom_output_args=BAD_PLAN)
    await runtime.dispatch("triage", {"key": "b"})
    await runtime.drain()
    async with runtime.ledger.reader() as reader:
        [failed] = await reader.list_runs(state="failed")
    return approval.run_id, failed.id


async def _prune(runtime: Runtime, run_id: int) -> None:
    """Clears content the way `ledger:prune` does, without its eligibility rules."""
    async with runtime.ledger.engine.begin() as conn:
        events = s.run_inputs.c.event_id
        inputs = (
            s.run_inputs.select().with_only_columns(events).where(s.run_inputs.c.run_id == run_id)
        )
        await conn.execute(
            update(s.trigger_events)
            .where(s.trigger_events.c.id.in_(inputs))
            .values(payload=None, content_pruned_at=PRUNED_AT)
        )
        await conn.execute(
            update(s.plans)
            .where(s.plans.c.run_id == run_id)
            .values(content=None, conclusion=None, content_pruned_at=PRUNED_AT)
        )


def _check_detail(detail: dict[str, Any], run_id: int) -> None:
    assert detail.keys() >= DETAIL_KEYS
    run = detail["run"]
    assert (run["id"], run["state"], run["agent_name"]) == (run_id, "proposed", "triage")
    assert run["contract_hash"]
    assert run["trace_id"]
    assert [h["to_state"] for h in detail["history"]][-1] == "proposed"
    [event] = detail["inputs"]
    assert (event["payload"], event["content_pruned_at"]) == (None, PRUNED_AT)
    assert detail["calls"]
    assert all(c["state"] == "closed" for c in detail["calls"])
    assert detail["cost_nanos"] == sum(c["actual_nanos"] or 0 for c in detail["calls"])
    plan = detail["plan"]
    assert plan["plan_hash"] == detail["approval"]["plan_hash"]
    assert (plan["content"], plan["content_pruned_at"]) == (None, PRUNED_AT)
    assert detail["approval"]["state"] == "approved"
    [execution] = detail["executions"]
    assert execution["execution"]["state"] == "succeeded"
    [attempt] = execution["attempts"]
    assert (attempt["kind"], attempt["receipt"]["status"]) == ("send", "success")


async def test_runs_list_filters_by_state_and_agent(runtime: Runtime, project: Path) -> None:  # noqa: F811
    done, failed = await _flow(runtime)

    code, out, err = run_cli(project, "--json", "runs", "list", "--state", "failed")
    assert code == 0, err
    assert [r["id"] for r in json.loads(out)] == [failed]
    code, out, _ = run_cli(project, "--json", "runs", "list", "--agent", "triage")
    assert [r["id"] for r in json.loads(out)] == [failed, done]
    code, out, _ = run_cli(project, "--json", "runs", "list", "--agent", "nobody")
    assert json.loads(out) == []
    code, out, _ = run_cli(project, "runs", "list")
    assert code == 0
    assert f"{done}\tproposed\ttriage" in out
    code, out, err = run_cli(project, "--json", "runs", "list", "--work-key", "triage:manual/b")
    assert code == 0, err
    assert [r["id"] for r in json.loads(out)] == [failed]


async def test_runs_list_and_the_api_filter_by_date_and_work_key(
    runtime: Runtime,
    project: Path,  # noqa: F811
) -> None:
    done, failed = await _flow(runtime)
    async with runtime.ledger.engine.begin() as conn:  # run a is older than the cut-off
        await conn.execute(update(s.runs).where(s.runs.c.id == done).values(created_at=CUTOFF - 1))
        await conn.execute(update(s.runs).where(s.runs.c.id == failed).values(created_at=CUTOFF))

    code, out, err = run_cli(project, "--json", "runs", "list", "--since", CUTOFF_ISO)
    assert code == 0, err
    assert [r["id"] for r in json.loads(out)] == [failed]
    code, _, err = run_cli(project, "runs", "list", "--since", "yesterday")
    assert code == 2, err

    app = create_app(runtime.settings, runtime.ledger, runtime.clock)
    transport = httpx.ASGITransport(app=app)
    auth = {"Authorization": "Bearer r-1"}
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        by_key = await client.get("/api/v1/runs?work_key=triage:manual/a", headers=auth)
        by_date = await client.get(f"/api/v1/runs?since={CUTOFF}", headers=auth)
    assert [r["id"] for r in by_key.json()["items"]] == [done]
    assert [r["id"] for r in by_date.json()["items"]] == [failed]


async def test_runs_show_and_the_api_expose_every_field_and_mark_pruned_content(
    runtime: Runtime,
    project: Path,  # noqa: F811
) -> None:
    done, _ = await _flow(runtime)
    await _prune(runtime, done)

    code, out, err = run_cli(project, "--json", "runs", "show", str(done))
    assert code == 0, err
    _check_detail(json.loads(out), done)
    code, text, _ = run_cli(project, "runs", "show", str(done))
    assert code == 0
    assert text.count("[pruned 1970-01-01]") == 2  # the event payload and the plan
    assert "trace:" in text
    code, _, err = run_cli(project, "runs", "show", "999")
    assert code == 7, err

    app = create_app(runtime.settings, runtime.ledger, runtime.clock)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/api/v1/runs/{done}", headers={"Authorization": "Bearer r-1"})
    assert response.status_code == 200
    _check_detail(response.json(), done)
