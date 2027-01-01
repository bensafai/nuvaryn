"""Control API `/api/v1`."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from integration.conftest import declare_reconcilable_and_disable
from integration.test_executor_protocol import _approve, _loop, _rows, _settings  # pyright: ignore[reportPrivateUsage]
from integration.test_restart_survival import _propose  # pyright: ignore[reportPrivateUsage]
from integration.test_run_limits import T0  # pyright: ignore[reportPrivateUsage]
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import MockExecutor
from nuvaryn.api.app import create_app
from nuvaryn.governance.ports import Ambiguous
from nuvaryn.runtime.roles import ledger_engine
from nuvaryn.settings.models import ApiSettings
from nuvaryn.testing.clock import ControllableClock

READ = {"Authorization": "Bearer r-1"}
OPS = {"Authorization": "Bearer a-1"}


@dataclass
class Api:
    client: httpx.AsyncClient
    ledger: SqlLedger
    clock: ControllableClock
    project: Path


@pytest.fixture
async def api(project: Path) -> AsyncIterator[Api]:
    async with _serve(project) as served:
        yield served


@contextlib.asynccontextmanager
async def _serve(project: Path) -> AsyncGenerator[Api]:
    tokens = {
        "viewer": {"scope": "read", "values": ["r-1"]},
        "ops": {"scope": "approve", "values": ["a-1"]},
    }
    base = _settings(project)
    settings = base.model_copy(
        update={"api": ApiSettings.model_validate(base.api.model_dump() | {"tokens": tokens})}
    )
    engine = ledger_engine(settings, project)
    clock = ControllableClock(T0)
    ledger = SqlLedger(engine, clock)
    transport = httpx.ASGITransport(app=create_app(settings, ledger, clock))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield Api(client, ledger, clock, project)
    await engine.dispose()


def _code(response: httpx.Response) -> str:
    return response.json()["error"]["code"]


async def test_runs_are_listed_with_a_keyset_cursor_and_shown_in_detail(api: Api) -> None:
    approvals = [await _propose(api.ledger, key) for key in ("b", "c", "d")]

    first = await api.client.get("/api/v1/runs", params={"limit": 2}, headers=READ)
    assert first.status_code == 200
    page = first.json()
    assert len(page["items"]) == 2
    second = await api.client.get(
        "/api/v1/runs", params={"limit": 2, "cursor": page["next_cursor"]}, headers=READ
    )
    rest = second.json()
    assert rest["next_cursor"] is None
    ids = [r["id"] for r in page["items"] + rest["items"]]
    assert ids == sorted(ids, reverse=True)
    assert len(ids) == 3
    filtered = await api.client.get(
        "/api/v1/runs", params={"agent": "limited", "state": "proposed"}, headers=READ
    )
    assert len(filtered.json()["items"]) == 3
    none = await api.client.get("/api/v1/runs", params={"since": T0 + 10**12}, headers=READ)
    assert none.json()["items"] == []

    detail = (await api.client.get(f"/api/v1/runs/{ids[-1]}", headers=READ)).json()
    assert detail["run"]["id"] == ids[-1]
    assert detail["run"]["contract_hash"]
    assert [h["to_state"] for h in detail["history"]][-1] == "proposed"
    assert detail["approval"]["plan_hash"] == approvals[0][1]
    assert detail["executions"] == []

    missing = await api.client.get("/api/v1/runs/999", headers=READ)
    assert (missing.status_code, _code(missing)) == (404, "not_found")


async def test_approvals_report_the_effective_state(api: Api) -> None:
    approval_id, digest = await _propose(api.ledger, "b")

    listed = await api.client.get("/api/v1/approvals", params={"state": "pending"}, headers=READ)
    assert [a["id"] for a in listed.json()["items"]] == [approval_id]
    shown = (await api.client.get(f"/api/v1/approvals/{approval_id}", headers=READ)).json()
    assert (shown["state"], shown["plan_hash"], shown["expires_at"]) == (
        "pending",
        digest,
        T0 + 10**12,
    )

    await api.clock.advance(10**6 + 1)  # past the approval's expiry
    shown = (await api.client.get(f"/api/v1/approvals/{approval_id}", headers=READ)).json()
    assert shown["state"] == "expired"
    late = await api.client.post(
        f"/api/v1/approvals/{approval_id}/decision",
        json={"decision": "approve", "plan_hash": digest},
        headers=OPS,
    )
    assert (late.status_code, _code(late)) == (409, "expired")
    assert (await api.client.get("/api/v1/approvals/999", headers=READ)).status_code == 404


async def test_decisions_use_the_token_name_and_map_conflicts_to_409(api: Api) -> None:
    approval_id, digest = await _propose(api.ledger, "b")
    url = f"/api/v1/approvals/{approval_id}/decision"

    invalid = await api.client.post(url, json={"decision": "approve"}, headers=OPS)
    assert (invalid.status_code, _code(invalid)) == (422, "validation_error")
    mismatch = await api.client.post(
        url, json={"decision": "approve", "plan_hash": "0" * 64}, headers=OPS
    )
    assert (mismatch.status_code, _code(mismatch)) == (409, "plan_hash_mismatch")

    ok = await api.client.post(
        url, json={"decision": "approve", "plan_hash": digest, "reason": "fine"}, headers=OPS
    )
    assert ok.status_code == 200
    assert ok.json()["state"] == "approved"
    again = await api.client.post(
        url, json={"decision": "reject", "plan_hash": digest}, headers=OPS
    )
    assert (again.status_code, _code(again)) == (409, "already_decided")

    [row] = await _rows(api.ledger, s.approvals)
    assert (row["decider"], row["decision_reason"]) == ("api:ops", "fine")
    assert len(await _rows(api.ledger, s.executions)) == 1
    unknown = await api.client.post(
        "/api/v1/approvals/999/decision",
        json={"decision": "approve", "plan_hash": digest},
        headers=OPS,
    )
    assert (unknown.status_code, _code(unknown)) == (404, "not_found")


async def test_reconciliation_is_resolved_over_the_api(api: Api) -> None:
    mail = MockExecutor("mail", effect_class="unsafe")
    note = MockExecutor("note")
    ids = await _approve(api.ledger, api.clock, [mail, note])
    mail.send_results.append(Ambiguous("connection reset"))
    assert await _loop(api.ledger, api.clock, api.project, [mail, note]).run_once() == ids[0]

    waiting = await api.client.get("/api/v1/executions?state=reconciliation_required", headers=OPS)
    assert [x["id"] for x in waiting.json()["items"]] == [ids[0]]
    page = await api.client.get("/api/v1/executions?limit=1", headers=OPS)
    assert ([x["id"] for x in page.json()["items"]], page.json()["next_cursor"]) == (
        [ids[1]],
        ids[1],
    )
    rest = await api.client.get(f"/api/v1/executions?cursor={ids[1]}", headers=OPS)
    assert [x["id"] for x in rest.json()["items"]] == [ids[0]]

    blocked = await api.client.post(
        f"/api/v1/executions/{ids[1]}/resolution", json={"resolution": "applied"}, headers=OPS
    )
    assert (blocked.status_code, _code(blocked)) == (409, "not_reconciliation_required")
    resolved = await api.client.post(
        f"/api/v1/executions/{ids[0]}/resolution",
        json={"resolution": "applied", "reason": "checked"},
        headers=OPS,
    )
    assert resolved.status_code == 200
    assert resolved.json()["resolution"] == "applied"
    first: dict[str, Any] = (await _rows(api.ledger, s.executions))[0]
    assert first["resolved_by"] == "api:ops"
    missing = await api.client.post(
        "/api/v1/executions/999/resolution", json={"resolution": "applied"}, headers=OPS
    )
    assert (missing.status_code, _code(missing)) == (404, "not_found")

    abandon = {"resolution": "abandoned", "reason": "outdated"}
    path = f"/api/v1/executions/{ids[1]}/resolution"
    ended = await api.client.post(path, json=abandon, headers=OPS)
    assert (ended.status_code, ended.json()["state"]) == (200, "failed")
    again = await api.client.post(path, json=abandon, headers=OPS)
    assert (again.status_code, _code(again)) == (409, "not_abandonable")


async def test_dispatch_is_idempotent_and_the_event_can_be_read(api: Api) -> None:
    body = {"agent": "triage", "idempotency_key": "k-1", "work_key_fields": {"key": "x"}}

    first = await api.client.post("/api/v1/dispatch", json=body, headers=OPS)
    assert first.status_code == 202
    assert first.json()["duplicate"] is False
    again = await api.client.post("/api/v1/dispatch", json=body, headers=OPS)
    assert again.json() == {"event_id": first.json()["event_id"], "duplicate": True}

    event = (
        await api.client.get(f"/api/v1/events/{again.json()['event_id']}", headers=READ)
    ).json()
    assert (event["source"], event["target_agent"], event["state"]) == (
        "manual",
        "triage",
        "received",
    )
    assert event["payload"]["key"] == "x"
    assert event["agents"] == []
    assert (await api.client.get("/api/v1/events/999", headers=READ)).status_code == 404


async def test_a_read_token_cannot_dispatch_and_nothing_is_stored(api: Api) -> None:
    denied = await api.client.post("/api/v1/dispatch", json={"agent": "triage"}, headers=READ)
    assert (denied.status_code, _code(denied)) == (403, "insufficient_scope")
    assert await _rows(api.ledger, s.trigger_events) == []


async def test_one_idempotency_key_dispatches_each_agent_once(api: Api) -> None:
    async def post(agent: str) -> dict[str, Any]:
        body = {"agent": agent, "idempotency_key": "2026-12-21"}
        return (await api.client.post("/api/v1/dispatch", json=body, headers=OPS)).json()

    triage, report = await post("triage"), await post("report")

    assert (triage["duplicate"], report["duplicate"]) == (False, False)
    assert await post("report") == {"event_id": report["event_id"], "duplicate": True}


@pytest.mark.parametrize(
    "body",
    [
        b'{"agent": NaN}',
        b'{"agent": 1, "\\ud800": "\\ud800"}',
        b'{"agent": "triage", "payload": {"x": NaN}}',
        b'{"agent": "triage", "payload": {"x": 1e999}}',
    ],
    ids=["nan", "surrogate", "payload nan", "payload infinity"],
)
async def test_an_invalid_body_is_a_well_formed_422_and_stores_nothing(
    api: Api, body: bytes
) -> None:
    headers = OPS | {"Content-Type": "application/json"}

    response = await api.client.post("/api/v1/dispatch", content=body, headers=headers)

    assert (response.status_code, _code(response)) == (422, "validation_error")
    assert await _rows(api.ledger, s.trigger_events) == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/runs/{n}"),
        ("GET", "/runs?cursor={n}"),
        ("GET", "/runs?since={n}"),
        ("GET", "/approvals?cursor={n}"),
        ("GET", "/approvals/{n}"),
        ("POST", "/approvals/{n}/decision"),
        ("POST", "/executions/{n}/resolution"),
        ("GET", "/events/{n}"),
    ],
)
@pytest.mark.parametrize("n", [2**63, -(2**63) - 1])
async def test_a_number_no_ledger_column_holds_is_a_422(
    api: Api, method: str, path: str, n: int
) -> None:
    body = (
        {"resolution": "applied"}
        if "resolution" in path
        else {"decision": "reject", "plan_hash": "x"}
    )
    response = await api.client.request(
        method, "/api/v1" + path.format(n=n), headers=OPS, json=body if method == "POST" else None
    )

    assert (response.status_code, _code(response)) == (422, "validation_error")


async def test_approving_for_a_disabled_agent_keeps_its_declared_effect_class(
    project: Path,
) -> None:
    declare_reconcilable_and_disable(project)
    async with _serve(project) as api:
        approval_id, digest = await _propose(api.ledger, "b", "triage")
        decided = await api.client.post(
            f"/api/v1/approvals/{approval_id}/decision",
            json={"decision": "approve", "plan_hash": digest},
            headers=OPS,
        )
        assert decided.status_code == 200, decided.text
        [execution] = await _rows(api.ledger, s.executions)
    assert execution["effect_class"] == "reconcilable"
