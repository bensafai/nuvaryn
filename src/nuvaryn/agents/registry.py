"""Agent registry: loads `agents.enabled` entries by dotted path, all entries for a check.

Registrations reference the user's upstream `Agent` as is, never a wrapper.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from pydantic_ai import Agent

from nuvaryn.agents.checks import (
    CheckIssue,
    check_contract,
    check_enabled,
    check_overrides,
    resolve,
)
from nuvaryn.agents.contract import (
    AgentContract,
    Plan,
    RunLimits,
)
from nuvaryn.agents.domain.contract import EffectClass
from nuvaryn.agents.domain.contract import binds as binds
from nuvaryn.settings import Settings
from nuvaryn.settings.sources import Provenance


@dataclass(frozen=True, slots=True)
class AgentRegistration:
    contract: AgentContract  # with the settings overrides applied
    agent: Agent[Any, Any]
    plan_schema: type[Plan]
    deps_factory: Callable[..., Any]
    guard: Callable[..., Any] | None
    executors: Mapping[str, object]  # action type -> executor


class RegistryError(Exception):
    def __init__(self, issues: list[CheckIssue]) -> None:
        self.issues = issues
        super().__init__("\n".join(str(issue) for issue in issues))


def _load_contract(name: str, path: str) -> AgentContract | CheckIssue:
    try:
        contract = resolve(path)
    except Exception as exc:  # any import-time error is a registration issue
        return CheckIssue("NVR-A001", name, f"{path!r} does not resolve: {exc}")
    if not isinstance(contract, AgentContract):
        return CheckIssue("NVR-A001", name, f"{path!r} is not an AgentContract")
    if contract.name != name:
        return CheckIssue(
            "NVR-A001", name, f"{path!r} is a contract named {contract.name!r}, not {name!r}"
        )
    return contract


def _register(contract: AgentContract) -> AgentRegistration:
    # check_contract already proved every path resolves to the right kind of object.
    return AgentRegistration(
        contract=contract,
        agent=cast("Agent[Any, Any]", resolve(contract.agent)),
        plan_schema=cast("type[Plan]", resolve(contract.plan_schema)),
        deps_factory=cast("Callable[..., Any]", resolve(contract.deps_factory)),
        guard=cast("Callable[..., Any]", resolve(contract.guard)) if contract.guard else None,
        executors={action.type: resolve(action.executor) for action in contract.actions},
    )


def load_registry(
    settings: Settings,
    provenance: Mapping[str, Provenance] | None = None,
    *,
    include_disabled: bool = False,
) -> dict[str, AgentRegistration]:
    """Resolve, override and check every enabled agent, with INCLUDE_DISABLED every configured one.
    Raises with all issues at once. `provenance` lets override issues name their source."""
    issues: list[CheckIssue] = []
    contracts: list[AgentContract] = []
    enabled = settings.agents.enabled
    names = dict.fromkeys([*enabled, *settings.agents.entries]) if include_disabled else enabled
    for name in names:
        entry = settings.agents.entries[name]
        loaded = _load_contract(name, entry.contract)
        if isinstance(loaded, CheckIssue):
            issues.append(loaded)
            continue
        override_issues = check_overrides(loaded, entry.limits, provenance)
        if not override_issues:
            merged = loaded.limits.model_dump() | entry.limits.model_dump(exclude_none=True)
            loaded = loaded.model_copy(update={"limits": RunLimits.model_validate(merged)})
        issues += override_issues
        issues += check_contract(loaded, settings)
        contracts.append(loaded)
    issues += check_enabled(c for c in contracts if c.name in enabled)
    if issues:
        raise RegistryError(issues)
    return {contract.name: _register(contract) for contract in contracts}


def declared_effect_classes(settings: Settings, agent: str) -> dict[str, EffectClass]:
    """Action type -> effect class from the contract of AGENT, enabled or not, because an approval
    fixes the class. Only this contract is loaded. Empty for an agent that is not configured."""
    entry = settings.agents.entries.get(agent)
    if entry is None:
        return {}
    loaded = _load_contract(agent, entry.contract)
    if isinstance(loaded, CheckIssue):
        raise RegistryError([loaded])
    return {action.type: action.effect_class for action in loaded.actions}


def executor_instance(executor: object, settings: Settings) -> Any:
    """An executor class is built with `from_settings(settings)` when it has one, else with no
    arguments. An instance is used as is."""
    if not isinstance(executor, type):
        return executor
    from_settings = getattr(executor, "from_settings", None)
    return from_settings(settings) if callable(from_settings) else executor()
