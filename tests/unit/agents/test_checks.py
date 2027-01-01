"""Registration checks NVR-A001…NVR-A013."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from nuvaryn.agents.checks import check_contract, check_enabled, check_overrides
from nuvaryn.agents.contract import AgentContract
from nuvaryn.settings import Settings
from nuvaryn.settings.models import AgentLimits
from nuvaryn.settings.sources import Provenance

M = "nvrn_check_sample"
SETTINGS = Settings.model_validate(
    {
        "budget": {"daily_cap_usd": "5"},
        "models": {
            "offline": True,
            "roles": {"default": {"chain": [{"provider": "openai", "model": "m"}]}},
            "embedding_roles": {"embed": {"chain": [{"provider": "openai", "model": "e"}]}},
        },
    }
)
LIMITS: dict[str, Any] = {
    "max_requests": 5,
    "max_tool_calls": 10,
    "max_input_tokens": 20_000,
    "max_output_tokens": 4_000,
    "max_output_tokens_per_request": 1_000,
    "max_wall_time_s": 120,
    "worst_case_usd": "0.50",
}


def _action(type_: str, params: str, **extra: Any) -> dict[str, Any]:
    return {
        "type": type_,
        "params_schema": f"{M}:{params}",
        "executor": f"{M}:LabelExecutor",
    } | extra


def _contract(**changes: Any) -> AgentContract:
    data: dict[str, Any] = {
        "schema_version": 1,
        "name": "triage",
        "version": "1",
        "agent": f"{M}:agent",
        "plan_schema": f"{M}:TriagePlan",
        "deps_factory": f"{M}:make_deps",
        "model_role": "default",
        "embedding_role": "embed",
        "triggers": [
            {"kind": "webhook", "source": "github", "event_types": ["issues.opened"]},
            {"kind": "manual"},
        ],
        "work_key": "triage:{host}/{owner}/{repo}#{number}",
        "guard": f"{M}:guard",
        "limits": dict(LIMITS),
        "actions": [_action("add_label", "AddLabel"), _action("comment", "Comment")],
        "approval": "required",
        "reads": [],
    }
    data.update(changes)
    return AgentContract.model_validate(data)


def _codes(contract: AgentContract) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for issue in check_contract(contract, SETTINGS):
        assert issue.agent == contract.name
        found.setdefault(issue.code, []).append(issue.message)
    return found


def test_valid_contract_passes_every_check() -> None:
    assert check_contract(_contract(), SETTINGS) == []


@pytest.mark.parametrize(
    ("changes", "code", "fragment"),
    [
        ({"agent": f"{M}:missing"}, "NVR-A001", "missing"),
        ({"agent": "no_such_module_xyz:agent"}, "NVR-A001", "no_such_module_xyz"),
        ({"deps_factory": f"{M}"}, "NVR-A001", "module:attribute"),
        ({"guard": f"{M}:nope"}, "NVR-A001", "nope"),
        ({"guard": f"{M}:async_guard"}, "NVR-A001", "async"),
        ({"agent": f"{M}:wrapped"}, "NVR-A002", "WrapperAgent"),
        ({"agent": f"{M}:not_an_agent"}, "NVR-A002", "Agent"),
        ({"agent": f"{M}:durable"}, "NVR-A003", "TemporalDurability"),
        ({"agent": f"{M}:spend"}, "NVR-A003", "SpendLimits"),
        ({"agent": f"{M}:steps"}, "NVR-A003", "StepPersistence"),
        ({"agent": f"{M}:wrap_up"}, "NVR-A003", "WrapUpAtLimits"),
        ({"agent": f"{M}:approval_tool"}, "NVR-A004", "delete_repo"),
        ({"agent": f"{M}:approval_toolset"}, "NVR-A004", "ApprovalRequiredToolset"),
        ({"agent": f"{M}:external"}, "NVR-A004", "ExternalToolset"),
        ({"agent": f"{M}:deferred_output"}, "NVR-A004", "DeferredToolRequests"),
        ({"agent": f"{M}:label_only"}, "NVR-A005", "TriagePlan"),
        (
            {"agent": f"{M}:not_a_plan", "plan_schema": f"{M}:NotAPlan"},
            "NVR-A005",
            "nuvaryn.Plan",
        ),
        ({"agent": f"{M}:flat", "plan_schema": f"{M}:FlatPlan"}, "NVR-A006", "params"),
        (
            {"agent": f"{M}:label_only", "plan_schema": f"{M}:LabelOnlyPlan"},
            "NVR-A006",
            "comment",
        ),
        (
            {
                "actions": [
                    _action("add_label", "AddLabel", effect_class="reconcilable"),
                    _action("comment", "Comment"),
                ]
            },
            "NVR-A007",
            "reconcile",
        ),
        ({"model_role": "missing"}, "NVR-A008", "missing"),
        ({"embedding_role": "absent"}, "NVR-A008", "absent"),
        ({"work_key": "triage:{owner}/{repo}"}, "NVR-A009", "source instance"),
        (
            {"limits": {**LIMITS, "max_output_tokens_per_request": 5_000}},
            "NVR-A010",
            "max_output_tokens_per_request",
        ),
        ({"limits": {**LIMITS, "worst_case_usd": "10"}}, "NVR-A010", "daily cap"),
        ({"reads": ["github"]}, "NVR-A013", "github"),
        (
            {
                "actions": [
                    _action("add_label", "AddLabel", executor="builtins:object"),
                    _action("comment", "Comment"),
                ]
            },
            "NVR-A014",
            "check_preconditions, send",
        ),
        (  # inherits the stubs of the protocol, implements only `send`
            {
                "actions": [
                    _action("add_label", "AddLabel", executor=f"{M}:InheritingExecutor"),
                    _action("comment", "Comment"),
                ]
            },
            "NVR-A014",
            "lacks check_preconditions",
        ),
    ],
)
def test_each_check_reports_its_failure(changes: dict[str, Any], code: str, fragment: str) -> None:
    codes = _codes(_contract(**changes))
    assert code in codes, codes
    assert any(fragment in message for message in codes[code]), codes[code]


@pytest.mark.parametrize("agent", ["step_logging", "wrap_up_prompt"])
def test_agent_behavior_capabilities_with_similar_names_pass(agent: str) -> None:
    assert "NVR-A003" not in _codes(_contract(agent=f"{M}:{agent}"))


def test_reconcilable_action_passes_with_a_reconciling_executor() -> None:
    action = _action(
        "add_label", "AddLabel", effect_class="reconcilable", executor=f"{M}:ReconcilingExecutor"
    )
    assert (
        check_contract(_contract(actions=[action, _action("comment", "Comment")]), SETTINGS) == []
    )


def test_all_issues_are_reported_at_once() -> None:
    codes = _codes(_contract(model_role="missing", reads=["github"], work_key="x:{owner}"))
    assert {"NVR-A008", "NVR-A009", "NVR-A013"} <= set(codes)


def test_overrides_may_only_tighten_contract_limits() -> None:
    contract = _contract()
    assert check_overrides(contract, AgentLimits(max_requests=3, worst_case_usd=None)) == []
    issues = check_overrides(contract, AgentLimits(max_requests=50))
    assert [i.code for i in issues] == ["NVR-A011"]
    # names the override source (the settings key) and the contract value
    assert f"agents.{contract.name}.limits.max_requests = 50" in issues[0].message
    assert f"contract value {contract.limits.max_requests}" in issues[0].message


def test_wall_time_override_is_whole_seconds_like_the_contract() -> None:
    with pytest.raises(ValidationError):
        AgentLimits(max_wall_time_s=1.5)  # pyright: ignore[reportArgumentType]


def test_schedule_names_must_be_unique_across_enabled_agents() -> None:
    def scheduled(name: str, schedule: str) -> AgentContract:
        trigger = {"kind": "schedule", "name": schedule, "cron": "0 3 * * *"}
        return _contract(name=name, triggers=[trigger], work_key="n:{source_instance}/{schedule}")

    assert check_enabled([scheduled("a_agent", "nightly"), scheduled("b_agent", "weekly")]) == []
    issues = check_enabled([scheduled("a_agent", "nightly"), scheduled("b_agent", "nightly")])
    assert [i.code for i in issues] == ["NVR-A012"]
    assert "nightly" in issues[0].message


def test_an_override_issue_names_where_the_override_was_set() -> None:
    """The toml line, env variable, profile or CLI flag behind the value."""
    contract = _contract()
    key = f"agents.{contract.name}.limits.max_requests"
    provenance = {key: Provenance("toml", "nuvaryn.toml", 12)}
    [issue] = check_overrides(contract, AgentLimits(max_requests=50), provenance)
    assert "(from toml nuvaryn.toml:12)" in issue.message
