"""Agent registry: explicit enabled list, dotted paths, numeric overrides only."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Generator
from typing import Any

import pydantic
import pytest

from nuvaryn.agents.registry import RegistryError, load_registry
from nuvaryn.settings import Settings

R = "nvrn_registry_sample"
UNUSED = "nvrn_registry_unused"
SOURCE = """
from nuvaryn.agents.contract import AgentContract
import nvrn_check_sample as s

M = "nvrn_check_sample"
LIMITS = {
    "max_requests": 5, "max_tool_calls": 10, "max_input_tokens": 20000,
    "max_output_tokens": 4000, "max_output_tokens_per_request": 1000,
    "max_wall_time_s": 120, "worst_case_usd": "0.50",
}

def _contract(name, triggers, work_key):
    return AgentContract.model_validate({
        "schema_version": 1, "approval": "required", "reads": [],
        "name": name, "version": "1", "agent": f"{M}:agent", "plan_schema": f"{M}:TriagePlan",
        "deps_factory": f"{M}:make_deps", "model_role": "default", "triggers": triggers,
        "work_key": work_key, "limits": LIMITS,
        "actions": [
            {"type": t, "params_schema": f"{M}:{p}", "executor": f"{M}:LabelExecutor"}
            for t, p in (("add_label", "AddLabel"), ("comment", "Comment"))
        ],
    })

triage = _contract("triage", [{"kind": "manual"}], "triage:{source_instance}")
nightly = _contract(
    "nightly", [{"kind": "schedule", "name": "nightly", "cron": "0 3 * * *"}],
    "nightly:{source_instance}/{schedule}",
)
nightly_twin = _contract(
    "nightly_twin", [{"kind": "schedule", "name": "nightly", "cron": "0 4 * * *"}],
    "n:{source_instance}/{schedule}",
)
not_a_contract = object()
"""


@pytest.fixture(scope="module", autouse=True)
def registry_modules(tmp_path_factory: pytest.TempPathFactory) -> Generator[None]:
    directory = tmp_path_factory.mktemp("registry")
    (directory / f"{R}.py").write_text(SOURCE, encoding="utf-8")
    (directory / f"{UNUSED}.py").write_text("raise RuntimeError('imported')\n", encoding="utf-8")
    sys.path.insert(0, str(directory))
    try:
        yield
    finally:
        sys.path.remove(str(directory))
        sys.modules.pop(R, None)


def _settings(enabled: list[str], **entries: Any) -> Settings:
    return Settings.model_validate(
        {
            "budget": {"daily_cap_usd": "5"},
            "models": {
                "offline": True,
                "roles": {"default": {"chain": [{"provider": "openai", "model": "m"}]}},
            },
            "agents": {"enabled": enabled, **entries},
        }
    )


def _codes(exc: pytest.ExceptionInfo[RegistryError]) -> list[str]:
    return [issue.code for issue in exc.value.issues]


def test_only_enabled_agents_load_by_dotted_path() -> None:
    sample: Any = importlib.import_module("nvrn_check_sample")

    registry = load_registry(
        _settings(
            ["triage"],
            triage={"contract": f"{R}:triage"},
            unused={"contract": f"{UNUSED}:contract"},
        )
    )

    assert list(registry) == ["triage"]
    registration = registry["triage"]
    assert registration.contract.name == "triage"
    assert registration.agent is sample.agent  # the upstream Agent itself, not a wrapper
    assert registration.plan_schema is sample.TriagePlan
    assert registration.deps_factory is sample.make_deps
    assert registration.guard is None
    assert registration.executors == {
        "add_label": sample.LabelExecutor,
        "comment": sample.LabelExecutor,
    }
    assert UNUSED not in sys.modules  # no import of disabled agents, no scanning


def test_numeric_override_that_tightens_applies() -> None:
    registry = load_registry(
        _settings(
            ["triage"],
            triage={"contract": f"{R}:triage", "limits": {"max_requests": 2}},
        )
    )

    limits = registry["triage"].contract.limits
    assert limits.max_requests == 2
    assert limits.max_tool_calls == 10


def test_override_beyond_the_contract_fails() -> None:
    settings = _settings(
        ["triage"], triage={"contract": f"{R}:triage", "limits": {"max_requests": 50}}
    )

    with pytest.raises(RegistryError) as exc:
        load_registry(settings)

    assert _codes(exc) == ["NVR-A011"]


@pytest.mark.parametrize(
    "entry",
    [
        {"contract": f"{R}:triage", "model_role": "other"},
        {"contract": f"{R}:triage", "limits": {"approval": "none"}},
    ],
)
def test_any_non_numeric_override_fails_validation(entry: dict[str, Any]) -> None:
    with pytest.raises(pydantic.ValidationError):
        _settings(["triage"], triage=entry)


@pytest.mark.parametrize(
    ("path", "fragment"),
    [
        (f"{R}:missing", "does not resolve"),
        (f"{R}:not_a_contract", "AgentContract"),
        (f"{R}:nightly", "named 'nightly'"),
    ],
)
def test_contract_path_must_resolve_to_the_named_contract(path: str, fragment: str) -> None:
    with pytest.raises(RegistryError) as exc:
        load_registry(_settings(["triage"], triage={"contract": path}))

    assert _codes(exc) == ["NVR-A001"]
    assert fragment in exc.value.issues[0].message


def test_checks_run_across_enabled_agents() -> None:
    settings = _settings(
        ["nightly", "nightly_twin"],
        nightly={"contract": f"{R}:nightly"},
        nightly_twin={"contract": f"{R}:nightly_twin"},
    )

    with pytest.raises(RegistryError) as exc:
        load_registry(settings)

    assert _codes(exc) == ["NVR-A012"]
    assert "NVR-A012" in str(exc.value)
