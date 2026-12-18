"""AgentContract shape, contract hash, JSON Schema export."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from nuvaryn.agents.contract import (
    AgentContract,
    ManualTrigger,
    ScheduleTrigger,
    WebhookTrigger,
    contract_hash,
    contract_json_schema,
)

COMMITTED_SCHEMA = Path(__file__).parents[3] / "schemas" / "agent-contract.schema.json"
LIMITS: dict[str, Any] = {
    "max_requests": 5,
    "max_tool_calls": 10,
    "max_input_tokens": 20_000,
    "max_output_tokens": 4_000,
    "max_output_tokens_per_request": 1_000,
    "max_wall_time_s": 120,
    "worst_case_usd": "0.50",
}


def _data(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": 1,
        "name": "triage",
        "version": "1",
        "agent": "app.agents.triage:agent",
        "plan_schema": "app.agents.triage:TriagePlan",
        "deps_factory": "app.agents.triage:make_deps",
        "model_role": "default",
        "triggers": [{"kind": "manual"}],
        "work_key": "triage:{host}/{owner}/{repo}#{number}",
        "limits": dict(LIMITS),
        "actions": [
            {
                "type": "add_label",
                "params_schema": "app.agents.triage:AddLabel",
                "executor": "app.executors:LabelExecutor",
            }
        ],
        "approval": "required",
        "reads": ["github"],
    }
    data.update(changes)
    return data


def test_minimal_contract_has_documented_defaults() -> None:
    contract = AgentContract.model_validate(_data())
    assert contract.embedding_role is None
    assert contract.guard is None
    assert contract.limits.max_attempts == 3
    assert contract.limits.worst_case_usd == Decimal("0.50")
    assert contract.actions[0].effect_class == "unsafe"
    assert contract.actions[0].preconditions is False


def test_contract_is_frozen_and_forbids_unknown_fields() -> None:
    contract = AgentContract.model_validate(_data())
    with pytest.raises(ValidationError):
        contract.name = "other"  # type: ignore[misc]
    with pytest.raises(ValidationError, match="extra"):
        AgentContract.model_validate(_data(colour="blue"))


@pytest.mark.parametrize(
    "changes",
    [
        {"schema_version": 2},
        {"name": "Triage"},
        {"name": "t"},
        {"name": "x" * 64},
        {"approval": "auto"},
        {"triggers": []},
        {"actions": []},
        {"work_key": "triage:{host"},
        {"limits": {**LIMITS, "max_requests": 0}},
        {"limits": {**LIMITS, "worst_case_usd": "-1"}},
        {"limits": {k: v for k, v in LIMITS.items() if k != "worst_case_usd"}},
    ],
)
def test_invalid_fields_are_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AgentContract.model_validate(_data(**changes))


def test_action_types_must_be_unique() -> None:
    action = _data()["actions"][0]
    with pytest.raises(ValidationError, match="add_label"):
        AgentContract.model_validate(_data(actions=[action, action]))


def test_trigger_binding_variants() -> None:
    triggers = [
        {"kind": "webhook", "source": "github", "event_types": ["issues.opened"]},
        {"kind": "schedule", "name": "nightly", "cron": "0 3 * * *"},
        {"kind": "schedule", "name": "berlin", "cron": "*/5 * * * *", "timezone": "Europe/Berlin"},
        {"kind": "manual"},
    ]
    contract = AgentContract.model_validate(_data(triggers=triggers))
    webhook, nightly, berlin, manual = contract.triggers
    assert isinstance(webhook, WebhookTrigger)
    assert isinstance(nightly, ScheduleTrigger)
    assert nightly.timezone == "UTC"
    assert isinstance(berlin, ScheduleTrigger)
    assert isinstance(manual, ManualTrigger)


@pytest.mark.parametrize(
    "trigger",
    [
        {"kind": "webhook", "source": "gitlab", "event_types": ["push"]},
        {"kind": "webhook", "source": "github", "event_types": []},
        {"kind": "schedule", "name": "bad", "cron": "61 * * * *"},
        {"kind": "schedule", "name": "bad", "cron": "0 3 * * *", "timezone": "Mars/Olympus"},
        {"kind": "email"},
    ],
)
def test_invalid_trigger_bindings_are_rejected(trigger: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AgentContract.model_validate(_data(triggers=[trigger]))


def test_effect_class_accepts_only_documented_values() -> None:
    action = {**_data()["actions"][0], "effect_class": "reconcilable", "preconditions": True}
    assert AgentContract.model_validate(_data(actions=[action])).actions[0].preconditions
    with pytest.raises(ValidationError):
        AgentContract.model_validate(_data(actions=[{**action, "effect_class": "maybe"}]))


def test_contract_hash_is_stable_over_field_order() -> None:
    data = _data()
    reordered = dict(reversed(list(data.items())))
    reordered["limits"] = dict(reversed(list(LIMITS.items())))
    first = contract_hash(AgentContract.model_validate(data))
    assert first == contract_hash(AgentContract.model_validate(reordered))
    assert first.startswith("sha256:")
    assert len(first) == len("sha256:") + 64


def test_contract_hash_changes_with_content() -> None:
    base = contract_hash(AgentContract.model_validate(_data()))
    assert base != contract_hash(AgentContract.model_validate(_data(version="2")))


def test_json_schema_export_lists_every_field() -> None:
    schema = contract_json_schema()
    assert schema["title"] == "AgentContract"
    assert set(schema["required"]) >= {"schema_version", "name", "agent", "limits", "actions"}
    assert set(schema["properties"]) == set(AgentContract.model_fields)


def test_committed_schema_matches_the_model() -> None:
    committed = json.loads(COMMITTED_SCHEMA.read_text(encoding="utf-8"))
    assert committed == contract_json_schema(), "run: uv run python scripts/export_agent_schema.py"
