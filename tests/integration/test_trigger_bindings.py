"""Webhook and schedule bindings route events to the bound agents only."""

from __future__ import annotations

import itertools
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlEventInbox, SqlLedger
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.agents.contract import AgentContract
from nuvaryn.ingestion.dispatcher import Dispatcher
from nuvaryn.ingestion.domain.events import IncomingEvent
from nuvaryn.orchestration.ports import Claimed
from nuvaryn.testing.clock import ControllableClock

pytestmark = pytest.mark.anyio

T0 = 1_800_000_000_000_000
REPO_KEY = "{host}/{owner}/{repo}#{number}"


def _contract(name: str, trigger: dict[str, Any], work_key: str) -> AgentContract:
    return AgentContract.model_validate(
        {
            "schema_version": 1,
            "name": name,
            "version": "1",
            "agent": "x:agent",
            "plan_schema": "x:P",
            "deps_factory": "x:make_deps",
            "model_role": "default",
            "triggers": [trigger],
            "work_key": f"{name}:{work_key}",
            "limits": {
                "max_requests": 1,
                "max_tool_calls": 1,
                "max_input_tokens": 1,
                "max_output_tokens": 1,
                "max_output_tokens_per_request": 1,
                "max_wall_time_s": 1,
                "worst_case_usd": "0.01",
            },
            "actions": [{"type": "note", "params_schema": "x:N", "executor": "x:E"}],
            "approval": "required",
            "reads": [],
        }
    )


def _webhook(*types: str) -> dict[str, Any]:
    return {"kind": "webhook", "source": "github", "event_types": list(types)}


CONTRACTS = {
    "issues": _contract("issues", _webhook("issues.opened"), REPO_KEY),
    "twin": _contract("twin", _webhook("issues.opened", "issues.edited"), REPO_KEY),
    "prs": _contract("prs", _webhook("pull_request.opened"), REPO_KEY),
    "nightly": _contract(
        "nightly", {"kind": "schedule", "name": "nightly", "cron": "0 2 * * *"}, "{schedule}"
    ),
    "hand": _contract("hand", {"kind": "manual"}, "{source_instance}"),
}
_DELIVERIES = itertools.count()
ISSUE = {"repository": {"name": "r", "owner": {"login": "o"}}, "issue": {"number": 7}}


@pytest.fixture
async def ledger(tmp_path: Path) -> AsyncIterator[SqlLedger]:
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{tmp_path / 'ledger.db'}")
    await upgrade_head(engine)
    yield SqlLedger(engine, ControllableClock(T0))
    await engine.dispose()


async def _store(
    ledger: SqlLedger, source: Any, instance: str, event_type: str, payload: dict[str, Any]
) -> None:
    clock = ControllableClock(T0)
    await SqlEventInbox(ledger, clock).store(
        IncomingEvent(
            source=source,
            source_instance=instance,
            delivery_id=f"d-{next(_DELIVERIES)}",
            event_type=event_type,
            actor="someone",
            event_time=T0,
            payload=payload,
            target_agent=None,
            trace_id="t",
        )
    )
    await Dispatcher(ledger, CONTRACTS, clock, "dispatcher:test").dispatch_pending()


async def _rows(ledger: SqlLedger, table: Any) -> list[dict[str, Any]]:
    async with ledger.engine.connect() as conn:
        stmt = select(table).order_by(*table.primary_key.columns)
        return [dict(r) for r in (await conn.execute(stmt)).mappings()]


async def test_webhook_event_reaches_every_bound_agent_and_no_other(ledger: SqlLedger) -> None:
    await _store(ledger, "github", "github.com", "issues.opened", ISSUE)

    [event] = await _rows(ledger, s.trigger_events)
    assert event["state"] == "dispatched"
    assert event["outcome_reason"] == "issues=dispatched, twin=dispatched"
    items = await _rows(ledger, s.work_items)
    assert sorted((i["agent_name"], i["work_key"]) for i in items) == [
        ("issues", "issues:github.com/o/r#7"),
        ("twin", "twin:github.com/o/r#7"),
    ]
    assert len(await _rows(ledger, s.runs)) == 2


async def test_agents_sharing_a_work_key_format_never_block_each_other(ledger: SqlLedger) -> None:
    await _store(ledger, "github", "github.com", "issues.opened", ISSUE)

    claimed: list[str] = []
    for _ in range(2):
        async with ledger.transaction() as session:
            result = await session.claim_next_run("w", T0, T0 + 60_000_000, "2027-01-15", 10**12)
        assert isinstance(result, Claimed)
        claimed.append(result.run.agent_name)

    assert sorted(claimed) == ["issues", "twin"]


async def test_schedule_event_reaches_the_agent_of_that_schedule(ledger: SqlLedger) -> None:
    await _store(ledger, "schedule", "nightly", "nightly", {"schedule": "nightly"})

    [item] = await _rows(ledger, s.work_items)
    assert (item["agent_name"], item["work_key"]) == ("nightly", "nightly:nightly")


async def test_event_without_binding_is_dropped_unbound(ledger: SqlLedger) -> None:
    await _store(ledger, "github", "github.com", "release.published", {})
    await _store(ledger, "schedule", "weekly", "weekly", {"schedule": "weekly"})

    events = await _rows(ledger, s.trigger_events)
    assert [e["state"] for e in events] == ["dropped_unbound", "dropped_unbound"]
    assert "release.published" in events[0]["outcome_reason"]
    assert await _rows(ledger, s.trigger_event_agents) == []


async def test_unresolvable_work_key_skips_that_agent(ledger: SqlLedger) -> None:
    await _store(ledger, "github", "github.com", "pull_request.opened", {"repository": {}})

    [event] = await _rows(ledger, s.trigger_events)
    assert event["state"] == "skipped_guard"
    [agent] = await _rows(ledger, s.trigger_event_agents)
    assert (agent["agent_name"], agent["reason"]) == ("prs", "work_key_unresolvable")
    assert await _rows(ledger, s.work_items) == []
