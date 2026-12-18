"""Run outcomes by plan: proposed with pending approval, noop, invalid output."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.usage import RequestUsage
from sqlalchemy import select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.governance.domain.plan_hash import plan_hash
from nuvaryn.runtime.logging import JsonFormatter

from .test_run_limits import T0, Answer, _contract, _finish, _loop, _queue  # pyright: ignore[reportPrivateUsage]
from .test_run_limits import ledger as ledger  # shared fixture

EXPIRY = 72 * 3600 * 1_000_000  # approvals.expiry_h default
ACTIONS: list[dict[str, Any]] = [{"type": "note", "params": {"text": "hi"}}]


def _answer(args: dict[str, Any]) -> Answer:
    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[ToolCallPart("final_result", args)],
            usage=RequestUsage(input_tokens=10, output_tokens=5),
        )

    return answer


class _Entries(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.entries: list[dict[str, Any]] = []
        self.setFormatter(JsonFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        self.entries.append(json.loads(self.format(record)))


@pytest.fixture
def logs() -> Iterator[list[dict[str, Any]]]:
    handler, root = _Entries(), logging.getLogger("nuvaryn")
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    yield handler.entries
    root.removeHandler(handler)
    root.setLevel(level)


async def _tables(ledger: SqlLedger) -> dict[str, list[dict[str, Any]]]:
    async with ledger.engine.connect() as conn:
        return {
            t.name: [dict(r) for r in (await conn.execute(select(t).order_by(t.c.id))).mappings()]
            for t in (s.runs, s.plans, s.approvals)
        }


async def test_plan_with_actions_is_proposed_with_a_pending_approval(
    ledger: SqlLedger, logs: list[dict[str, Any]]
) -> None:
    contract = _contract()
    run_id = await _queue(ledger, contract)

    await _loop(ledger, contract, _answer({"conclusion": "do it", "actions": ACTIONS})).run_once()

    tables = await _tables(ledger)
    [run], [plan], [approval] = tables["runs"], tables["plans"], tables["approvals"]
    assert run["state"] == "proposed"
    assert (plan["run_id"], plan["plan_hash"], plan["action_count"], plan["conclusion"]) == (
        run_id,
        plan_hash("1", ACTIONS),
        1,
        "do it",
    )
    assert plan["content"] == {"conclusion": "do it", "actions": ACTIONS}
    assert (approval["plan_id"], approval["work_item_id"]) == (plan["id"], run["work_item_id"])
    assert (approval["state"], approval["expires_at"]) == ("pending", T0 + EXPIRY)
    [entry] = [e for e in logs if e["msg"].startswith("approval created")]
    assert (entry["run_id"], entry["trace_id"]) == (run_id, "trace-1")
    assert f"approval_id={approval['id']}" in entry["msg"]
    assert f"plan_hash={plan['plan_hash']}" in entry["msg"]


async def test_empty_plan_completes_as_noop_without_an_approval(
    ledger: SqlLedger, logs: list[dict[str, Any]]
) -> None:
    contract = _contract()
    await _queue(ledger, contract)

    await _loop(ledger, contract, _finish).run_once()

    tables = await _tables(ledger)
    assert [r["state"] for r in tables["runs"]] == ["completed_noop"]
    assert [(p["action_count"], p["conclusion"]) for p in tables["plans"]] == [(0, "nothing to do")]
    assert tables["approvals"] == []
    assert not [e for e in logs if e["msg"].startswith("approval created")]


async def test_invalid_output_fails_without_plan_or_approval(ledger: SqlLedger) -> None:
    contract = _contract()
    await _queue(ledger, contract)

    await _loop(
        ledger, contract, _answer({"conclusion": "x", "actions": [{"type": "rm"}]})
    ).run_once()

    tables = await _tables(ledger)
    assert [(r["state"], r["failure_reason"]) for r in tables["runs"]] == [
        ("failed", "output_validation")
    ]
    assert tables["plans"] == tables["approvals"] == []
