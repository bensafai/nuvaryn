"""Registration checks NVR-A001…NVR-A014.

Every check runs and every issue is reported, so one `nvrn agents:check` shows all problems.
Upstream classes are detected by MRO qualified-name strings, never by importing private modules.
"""

from __future__ import annotations

import importlib
import inspect
import types
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Union, cast, get_args, get_origin

from pydantic import BaseModel
from pydantic_ai import Agent, DeferredToolRequests
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.toolsets import AbstractToolset, CombinedToolset, FunctionToolset, WrapperToolset

from nuvaryn.agents.contract import AgentContract, Plan, ScheduleTrigger, WebhookTrigger
from nuvaryn.governance.ports import ExecutorAdapter
from nuvaryn.ingestion.ports import work_key_issues
from nuvaryn.settings import Settings
from nuvaryn.settings.models import AgentLimits
from nuvaryn.settings.sources import Provenance

# durability, and the pydantic-ai-harness 0.81.0 capabilities that
# keep their own budget, step state or limit handling beside the ledger. Matched by qualname
# because pydantic-ai-harness is not a dependency.
FORBIDDEN_CAPABILITIES = frozenset(
    {
        "BaseDurabilityCapability",
        "TemporalDurability",
        "DBOSDurability",
        "PrefectDurability",
        "HatchetDurability",
        "SpendLimits",
        "StepPersistence",
        "WrapUpAtLimits",
    }
)
DEFERRED_CAPABILITIES = frozenset({"HandleDeferredToolCalls"})
DEFERRED_TOOLSETS = frozenset({"ApprovalRequiredToolset", "ExternalToolset"})


@dataclass(frozen=True, slots=True)
class CheckIssue:
    code: str
    agent: str
    message: str

    def __str__(self) -> str:
        return f"{self.code} [{self.agent}] {self.message}"


@dataclass
class _Report:
    agent: str
    issues: list[CheckIssue] = field(default_factory=list[CheckIssue])

    def add(self, code: str, message: str) -> None:
        self.issues.append(CheckIssue(code, self.agent, message))


def resolve(path: str) -> object:
    """Import `module:attribute` (attribute may be dotted). Only registration calls this."""
    module_name, sep, attribute = path.partition(":")
    if not sep or not module_name or not attribute:
        raise LookupError(f"{path!r} is not a module:attribute path")
    obj: object = importlib.import_module(module_name)
    for part in attribute.split("."):
        obj = getattr(obj, part)
    return obj


def _qualnames(obj: object) -> set[str]:
    return {cls.__qualname__ for cls in type(obj).__mro__}


def _resolve_all(contract: AgentContract, report: _Report) -> dict[str, object]:
    paths = [contract.agent, contract.plan_schema, contract.deps_factory]
    paths += [contract.guard] if contract.guard else []
    paths += [p for a in contract.actions for p in (a.params_schema, a.executor)]
    resolved: dict[str, object] = {}
    for path in dict.fromkeys(paths):
        try:
            resolved[path] = resolve(path)
        except Exception as exc:  # any import-time error is a registration issue
            report.add("NVR-A001", f"{path!r} does not resolve: {type(exc).__name__}: {exc}")
    for path in (contract.deps_factory, contract.guard):
        if path in resolved and not callable(resolved[path]):
            report.add("NVR-A001", f"{path!r} is not callable")
    if inspect.iscoroutinefunction(resolved.get(contract.guard or "")):
        report.add("NVR-A001", f"guard {contract.guard!r} is async, a guard is a plain function")
    for action in contract.actions:
        params = resolved.get(action.params_schema)
        if params is not None and not (isinstance(params, type) and issubclass(params, BaseModel)):
            report.add("NVR-A001", f"{action.params_schema!r} is not a pydantic model")
    return resolved


def _walk_toolsets(roots: Iterable[AbstractToolset[Any]]) -> Iterator[AbstractToolset[Any]]:
    # Upstream `apply` visits leaves only, so wrappers such as ApprovalRequiredToolset need this.
    stack = list(roots)
    while stack:
        toolset = stack.pop()
        yield toolset
        if isinstance(toolset, WrapperToolset):
            stack.append(toolset.wrapped)
        elif isinstance(toolset, CombinedToolset):
            stack.extend(toolset.toolsets)


def _output_types(spec: object) -> list[object]:
    if isinstance(spec, Sequence) and not isinstance(spec, str):
        return [t for item in cast("Sequence[object]", spec) for t in _output_types(item)]
    if get_origin(spec) in (Union, types.UnionType):
        return [t for arg in get_args(spec) for t in _output_types(arg)]
    return [spec]


def _check_agent(agent: object, plan: object, contract: AgentContract, report: _Report) -> None:
    if "WrapperAgent" in _qualnames(agent):
        report.add("NVR-A002", f"{contract.agent!r} is a WrapperAgent, pass the plain Agent")
        return
    if not isinstance(agent, Agent):
        report.add("NVR-A002", f"{contract.agent!r} is not a pydantic_ai.Agent")
        return
    typed = cast("Agent[Any, Any]", agent)

    capabilities: list[AbstractCapability[Any]] = []
    typed.root_capability.apply(capabilities.append)
    for capability in capabilities:
        name = type(capability).__qualname__
        if _qualnames(capability) & FORBIDDEN_CAPABILITIES:
            report.add("NVR-A003", f"forbidden capability {name}")
        if _qualnames(capability) & DEFERRED_CAPABILITIES:
            report.add("NVR-A004", f"deferred tool handling capability {name}")

    roots = list(typed.toolsets)
    # shortcut: a per-run ToolsetFunc is not inspectable here, check it at run start if one appears.
    if isinstance(capability_toolset := typed.root_capability.get_toolset(), AbstractToolset):
        roots.append(cast("AbstractToolset[Any]", capability_toolset))
    for toolset in _walk_toolsets(roots):
        if _qualnames(toolset) & DEFERRED_TOOLSETS:
            report.add("NVR-A004", f"deferred tool toolset {type(toolset).__qualname__}")
        if isinstance(toolset, FunctionToolset):
            for name, tool in toolset.tools.items():
                if tool.requires_approval:
                    report.add("NVR-A004", f"tool {name!r} requires approval (requires_approval)")

    outputs = _output_types(typed.output_type)
    if DeferredToolRequests in outputs:
        report.add("NVR-A004", "DeferredToolRequests is in the output type")
    if plan is not None and outputs != [plan]:
        report.add("NVR-A005", f"output type must be exactly {contract.plan_schema!r}")


def _strip_annotated(tp: object) -> object:
    return get_args(tp)[0] if get_origin(tp) is Annotated else tp


def _plan_action_types(plan: type[BaseModel]) -> set[str] | None:
    """Discriminator values of the plan's action union. None when the shape is not one."""
    actions = plan.model_fields.get("actions")
    annotation = _strip_annotated(actions.annotation if actions else None)
    if get_origin(annotation) is not list:
        return None
    item = _strip_annotated(get_args(annotation)[0])
    members = get_args(item) if get_origin(item) in (Union, types.UnionType) else (item,)
    found: set[str] = set()
    for member in members:
        member = _strip_annotated(member)
        if not (isinstance(member, type) and issubclass(member, BaseModel)):
            return None
        type_field = member.model_fields.get("type")
        if type_field is None or get_origin(type_field.annotation) is not Literal:
            return None
        if "params" not in member.model_fields:  # what the plan hash covers and the executor gets
            return None
        found.update(str(v) for v in get_args(type_field.annotation))
    return found


def _check_plan(plan: object, contract: AgentContract, report: _Report) -> None:
    if not (isinstance(plan, type) and issubclass(plan, Plan)):
        report.add("NVR-A005", f"{contract.plan_schema!r} must subclass nuvaryn.Plan")
        return
    declared = {a.type for a in contract.actions}
    found = _plan_action_types(plan)
    if found is None:
        report.add(
            "NVR-A006",
            "plan actions must be a list of models with a Literal `type` and a `params` field",
        )
    elif found != declared:
        missing, extra = sorted(declared - found), sorted(found - declared)
        report.add("NVR-A006", f"plan action types differ: missing {missing}, undeclared {extra}")


def _configured_integrations(settings: Settings) -> set[str]:
    """`github` and `github:<instance>` for every GitHub instance with a read token."""
    named = {f"github:{n}" for n, i in settings.integrations.github.items() if i.read_token}
    return named | ({"github"} if named else set())


def _has_method(executor: object, name: str) -> bool:
    """Implemented, not only inherited from the protocol, whose methods do nothing."""
    method = getattr(executor, name, None)
    return callable(method) and getattr(method, "__func__", method) is not getattr(
        ExecutorAdapter, name
    )


def check_contract(contract: AgentContract, settings: Settings) -> list[CheckIssue]:
    """NVR-A001…A010, A013 and A014 for one contract, with settings overrides already applied."""
    report = _Report(contract.name)
    resolved = _resolve_all(contract, report)
    plan = resolved.get(contract.plan_schema)
    if plan is not None:
        _check_plan(plan, contract, report)
    if (agent := resolved.get(contract.agent)) is not None:
        _check_agent(agent, plan, contract, report)

    for action in contract.actions:
        executor = resolved.get(action.executor)
        missing = [m for m in ("check_preconditions", "send") if not _has_method(executor, m)]
        if executor is not None and missing:
            report.add("NVR-A014", f"action {action.type!r}: executor lacks {', '.join(missing)}")
        reconciles = _has_method(executor, "reconcile")
        if executor is not None and action.effect_class == "reconcilable" and not reconciles:
            report.add(
                "NVR-A007", f"action {action.type!r} is reconcilable, executor lacks reconcile"
            )

    roles = settings.models
    if contract.model_role not in roles.roles:
        report.add("NVR-A008", f"model role {contract.model_role!r} is not in [models.roles]")
    if contract.embedding_role and contract.embedding_role not in roles.embedding_roles:
        report.add(
            "NVR-A008",
            f"embedding role {contract.embedding_role!r} is not in [models.embedding_roles]",
        )

    sources = [
        t.source if isinstance(t, WebhookTrigger) else "schedule"
        for t in contract.triggers
        if isinstance(t, WebhookTrigger | ScheduleTrigger)
    ]
    for issue in work_key_issues(contract.work_key, sources):
        report.add("NVR-A009", issue)

    limits = contract.limits
    if limits.max_output_tokens_per_request > limits.max_output_tokens:
        report.add("NVR-A010", "max_output_tokens_per_request exceeds max_output_tokens")
    if limits.worst_case_usd > settings.budget.daily_cap_usd:
        report.add("NVR-A010", "worst_case_usd exceeds the daily cap budget.daily_cap_usd")

    configured = _configured_integrations(settings)
    for name in contract.reads:
        if name not in configured:
            report.add("NVR-A013", f"integration {name!r} is not configured with a read credential")
    return report.issues


def check_overrides(
    contract: AgentContract,
    overrides: AgentLimits,
    provenance: Mapping[str, Provenance] | None = None,
) -> list[CheckIssue]:
    """NVR-A011: settings may only tighten the contract's limits. `provenance`, from
    `LoadedSettings`, names where each override was set."""
    report = _Report(contract.name)
    for name, value in overrides.model_dump(exclude_none=True).items():
        if value > (limit := getattr(contract.limits, name)):
            key = f"agents.{contract.name}.limits.{name}"
            message = f"override {key} = {value} exceeds the contract value {limit}"
            if provenance and (source := provenance.get(key)):
                message += f" (from {source.describe()})"
            report.add("NVR-A011", message)
    return report.issues


def check_enabled(contracts: Iterable[AgentContract]) -> list[CheckIssue]:
    """NVR-A012 across enabled agents: schedule names are unique."""
    owners: defaultdict[str, list[str]] = defaultdict(list)
    for contract in contracts:
        for trigger in contract.triggers:
            if isinstance(trigger, ScheduleTrigger):
                owners[trigger.name].append(contract.name)
    return [
        CheckIssue("NVR-A012", ", ".join(agents), f"schedule name {name!r} is used more than once")
        for name, agents in owners.items()
        if len(agents) > 1
    ]
