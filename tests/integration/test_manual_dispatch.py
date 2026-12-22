"""Manual dispatch through the CLI and the dispatcher."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
from sqlalchemy import select
from typer.testing import CliRunner

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.agents.registry import load_registry
from nuvaryn.cli.main import app
from nuvaryn.ingestion.dispatcher import Dispatcher
from nuvaryn.runtime.clock import SystemClock
from nuvaryn.runtime.roles import ledger_engine
from nuvaryn.settings import load_settings


def _cli(root: Path, *args: str) -> tuple[int, str, str]:
    result = CliRunner().invoke(
        app, ["--settings", str(root / "nuvaryn.toml"), *args], env={"NUVARYN_PROFILE": "dev"}
    )
    return result.exit_code, result.stdout, result.stderr


def _dispatch(root: Path, *args: str) -> dict[str, Any]:
    code, out, err = _cli(root, "--json", "dispatch", *args)
    assert code == 0, err
    return json.loads(out)


def _run_dispatcher(root: Path) -> dict[str, list[dict[str, Any]]]:
    """Dispatch every received event, then return the touched tables."""

    async def go() -> dict[str, list[dict[str, Any]]]:
        settings = load_settings(root, profile="dev").settings
        registry = load_registry(settings)
        engine = ledger_engine(settings, root)
        try:
            ledger = SqlLedger(engine, SystemClock())
            contracts = {name: r.contract for name, r in registry.items()}
            await Dispatcher(ledger, contracts, SystemClock(), "dispatcher:test").dispatch_pending()
            tables = (s.trigger_events, s.trigger_event_agents, s.work_items, s.runs)
            async with engine.connect() as conn:
                return {
                    t.name: [dict(r) for r in (await conn.execute(select(t))).mappings()]
                    for t in tables
                }
        finally:
            await engine.dispose()

    return anyio.run(go)


def test_dispatch_creates_work_item_and_queued_run(project: Path) -> None:
    event_id = _dispatch(project, "triage", "--key", "42")["event_id"]

    db = _run_dispatcher(project)

    [event] = db["trigger_events"]
    assert (event["id"], event["source"], event["target_agent"]) == (event_id, "manual", "triage")
    assert event["state"] == "dispatched"
    assert event["outcome_reason"]
    assert event["outcome_at"] is not None
    [item] = db["work_items"]
    assert (item["work_key"], item["pending_version"]) == ("triage:manual/42", 1)
    [run] = db["runs"]
    assert (run["state"], run["work_item_id"], run["agent_name"]) == (
        "queued",
        item["id"],
        "triage",
    )
    assert run["trace_id"] == event["trace_id"]
    [outcome] = db["trigger_event_agents"]
    assert (outcome["outcome"], outcome["run_id"], outcome["item_version"]) == (
        "dispatched",
        run["id"],
        1,
    )


def test_second_dispatch_coalesces_into_the_queued_run(project: Path) -> None:
    _dispatch(project, "triage", "--key", "42")
    _run_dispatcher(project)
    _dispatch(project, "triage", "--key", "42")

    db = _run_dispatcher(project)

    assert [e["state"] for e in db["trigger_events"]] == ["dispatched", "coalesced"]
    [run] = db["runs"]
    [item] = db["work_items"]
    assert item["pending_version"] == 2
    assert [(o["outcome"], o["run_id"]) for o in db["trigger_event_agents"]] == [
        ("dispatched", run["id"]),
        ("coalesced", run["id"]),
    ]


def test_dispatch_to_an_unbound_agent_is_dropped(project: Path) -> None:
    _dispatch(project, "ghost")

    db = _run_dispatcher(project)

    [event] = db["trigger_events"]
    assert event["state"] == "dropped_unbound"
    assert "ghost" in event["outcome_reason"]
    assert db["trigger_event_agents"] == db["work_items"] == db["runs"] == []


def test_idempotency_key_stores_one_event(project: Path) -> None:
    first = _dispatch(project, "triage", "--idempotency-key", "abc")
    second = _dispatch(project, "triage", "--idempotency-key", "abc")

    assert first["event_id"] == second["event_id"]
    assert (first["duplicate"], second["duplicate"]) == (False, True)


def test_payload_file_is_stored_on_the_event(project: Path) -> None:
    (project / "payload.json").write_text('{"issue": 7}', encoding="utf-8")
    _dispatch(project, "triage", "--payload", str(project / "payload.json"))

    [event] = _run_dispatcher(project)["trigger_events"]
    assert event["payload"]["data"] == {"issue": 7}


def test_a_payload_that_is_not_storable_json_is_a_usage_error(project: Path) -> None:
    (project / "payload.json").write_text('{"x": NaN}', encoding="utf-8")

    code, _, err = _cli(project, "dispatch", "triage", "--payload", str(project / "payload.json"))

    assert (code, "not storable JSON" in err) == (2, True)
