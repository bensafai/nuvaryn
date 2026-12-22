"""Agent runner: one attempt of one run through the upstream run API.

The framework supplies the metered model, the usage limits, the wall-time timeout and the deps.
The agent is used as is, never wrapped. The loop is not checkpointed: a lost attempt
re-runs the whole agent step.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import pydantic_ai
from pydantic import ValidationError
from pydantic_ai import capture_run_messages
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import RunTimedOut, UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter
from pydantic_ai.models import Model
from pydantic_ai.usage import UsageLimits
from pydantic_core import PydanticSerializationError

from nuvaryn.agents.contract import RunLimits
from nuvaryn.agents.registry import AgentRegistration
from nuvaryn.agents.untrusted import format_events
from nuvaryn.governance.ports import plan_hash
from nuvaryn.orchestration.ports import (
    AGENT_NOT_ENABLED,
    CEILING_UNENFORCEABLE,
    METERING_REFUSED,
    OUTPUT_VALIDATION,
    UNHANDLED_ERROR,
    AttemptOutcome,
    Claimed,
    NewPlan,
    RunResult,
    TriggerEventRow,
    usage_limit_reason,
)
from nuvaryn.routing.ports import (
    CeilingBreached,
    CeilingUnenforceable,
    Embedder,
    MeteringSink,
    OfflineRefusal,
    OutputBudgetExhausted,
    RunMeter,
    UnpricedModel,
)
from nuvaryn.settings import Settings
from nuvaryn.types import BudgetExceeded, FencedRef, StaleFencingToken, storable_text

_log = logging.getLogger(__name__)

# Upstream names the limit in its message, e.g. "would exceed the request_limit of 5".
_UPSTREAM_LIMIT = re.compile(r"\b(request|tool_calls|input_tokens|output_tokens)_limit\b")
_CONTRACT_LIMIT = {
    "request": "max_requests",
    "tool_calls": "max_tool_calls",
    "input_tokens": "max_input_tokens",
    "output_tokens": "max_output_tokens",
}


def usage_limits(limits: RunLimits) -> UsageLimits:
    """The contract limits that upstream enforces. Wall time goes to `timeout=`."""
    return UsageLimits(
        request_limit=limits.max_requests,
        tool_calls_limit=limits.max_tool_calls,
        input_tokens_limit=limits.max_input_tokens,
        output_tokens_limit=limits.max_output_tokens,
    )


class AgentRunner:
    def __init__(
        self,
        registrations: Mapping[str, AgentRegistration],
        models: Mapping[str, Model],
        *,
        sink: MeteringSink,
        guard: Callable[[RunMeter], AbstractCapability[Any]],
        read_clients: Mapping[str, object],
        settings: Settings,
        embedder: Callable[[RunMeter], Embedder] | None = None,
    ) -> None:
        # Runs log structured lines and may be offline: no first-run banner, whose display also
        # starts a version request to pydantic.dev. Upstream offers this switch to frameworks.
        pydantic_ai.BANNER_ENABLED = False
        self._registrations = registrations
        self._embedder = embedder  # run-bound, so embedding calls book to the run
        self._guard = guard  # routing's run sentinel, wired by the composition root
        self._models = models
        self._sink = sink
        self._read_clients = read_clients
        # Project deps factories see no credential but read tokens:
        # write tokens, approve tokens, webhook secrets, provider keys and the ledger password
        # would let agent code act, approve, self-trigger, bypass metering or write the ledger.
        # model_copy is shallow, so each nested level is rebuilt and the caller keeps its values.
        github = {
            name: instance.model_copy(update={"write_token": None})
            for name, instance in settings.integrations.github.items()
        }
        providers = {
            name: provider.model_copy(update={"api_key": None})
            for name, provider in settings.providers.items()
        }
        self._settings = settings.model_copy(
            update={
                "integrations": settings.integrations.model_copy(update={"github": github}),
                "providers": providers,
                "database": settings.database.model_copy(update={"password": None}),
                "ingestion": settings.ingestion.model_copy(update={"sources": {}}),
                "api": settings.api.model_copy(update={"tokens": {}}),
            }
        )

    async def run(self, claimed: Claimed) -> AttemptOutcome:
        """Run one attempt. A lost claim (StaleFencingToken) propagates: the attempt stops."""
        registration = self._registrations.get(claimed.run.agent_name)
        if registration is None:  # queued before the agent was taken out of `agents.enabled`
            result = RunResult("failed", claimed.attempt_no, AGENT_NOT_ENABLED)
            return AttemptOutcome(result, b"[]")
        contract = registration.contract
        limits = contract.limits
        meter = RunMeter(
            sink=self._sink,
            run=FencedRef(claimed.run.id, claimed.fencing_token),
            attempt_no=claimed.attempt_no,
            reservation_id=claimed.reservation_id,
            max_output_tokens=limits.max_output_tokens,
        )
        with capture_run_messages() as messages:
            try:  # the deps factory is project code: its failure ends this run, not the worker
                extra: dict[str, Any] = {}
                if contract.embedding_role is not None and self._embedder is not None:
                    extra["embedder"] = self._embedder(meter)
                # `github` names every GitHub instance, `github:<instance>` one
                wanted = set(contract.reads)
                reads = {
                    n: c for n, c in self._read_clients.items() if {n, n.split(":")[0]} & wanted
                }
                deps = registration.deps_factory(reads, self._settings, **extra)
                prompt = format_events([_Event(e) for e in claimed.inputs])
                run = await registration.agent.run(
                    prompt,
                    model=self._models[contract.model_role],
                    deps=deps,
                    model_settings={
                        "max_tokens": limits.max_output_tokens_per_request,
                        "timeout": self._settings.models.request_timeout_s,
                    },
                    usage_limits=usage_limits(limits),
                    timeout=limits.max_wall_time_s,
                    capabilities=[self._guard(meter)],
                    metadata={"trace_id": claimed.run.trace_id, "run_id": claimed.run.id},
                )
                plan = registration.plan_schema.model_validate(run.output)
            except StaleFencingToken:
                raise  # the claim is lost: no run end, recovery settles the attempt
            except Exception as exc:
                result = _failure(claimed.attempt_no, exc)
                if result.failure_reason == UNHANDLED_ERROR:
                    _log.warning("run attempt failed", exc_info=True)
                return AttemptOutcome(result, _transcript(messages))
        try:
            content: dict[str, Any] = plan.model_dump(mode="json")
            content["conclusion"] = storable_text(plan.conclusion)  # shown only, not hashed
            digest = plan_hash(contract.version, content["actions"])
        except ValueError:  # NaN, infinity or half a surrogate pair: nobody could approve its hash
            _log.warning("plan has no canonical JSON form", exc_info=True)
            result = RunResult("failed", claimed.attempt_no, OUTPUT_VALIDATION)
            return AttemptOutcome(result, _transcript(run.all_messages()))
        result = RunResult(
            state="proposed" if plan.actions else "completed_noop",
            attempt_no=claimed.attempt_no,
            plan=NewPlan(
                schema_version=contract.version,
                plan_hash=digest,
                action_count=len(plan.actions),
                conclusion=plan.conclusion,
                content=content,
            ),
        )
        return AttemptOutcome(result, _transcript(run.all_messages()))


def _transcript(messages: list[ModelMessage]) -> bytes:
    """The messages as JSON. A message that has no JSON form must not lose the run's end."""
    try:
        return ModelMessagesTypeAdapter.dump_json(messages)
    except PydanticSerializationError:
        _log.warning("transcript not serializable, stored empty", exc_info=True)
        return b"[]"


def _failure(attempt_no: int, exc: Exception) -> RunResult:
    """Map an attempt's exception to its run end."""
    if isinstance(exc, UsageLimitExceeded):
        match = _UPSTREAM_LIMIT.search(str(exc))
        name = _CONTRACT_LIMIT[match.group(1)] if match else "unknown"
        return RunResult("failed_limit", attempt_no, usage_limit_reason(name))
    if isinstance(exc, RunTimedOut):
        return RunResult("failed_limit", attempt_no, usage_limit_reason("max_wall_time_s"))
    if isinstance(exc, OutputBudgetExhausted):
        return RunResult("failed_limit", attempt_no, usage_limit_reason("max_output_tokens"))
    if isinstance(exc, BudgetExceeded | CeilingBreached | OfflineRefusal | UnpricedModel):
        return RunResult("failed_limit", attempt_no, METERING_REFUSED)
    if isinstance(exc, CeilingUnenforceable):
        return RunResult("failed", attempt_no, f"{CEILING_UNENFORCEABLE}: {exc}")
    if isinstance(exc, UnexpectedModelBehavior | ValidationError):
        return RunResult("failed", attempt_no, OUTPUT_VALIDATION)
    return RunResult("failed", attempt_no, UNHANDLED_ERROR)


@dataclass(frozen=True, slots=True)
class _Event:
    """A stored trigger event as `format_events` reads it (payload never None)."""

    row: TriggerEventRow

    @property
    def source(self) -> str:
        return self.row.source

    @property
    def event_type(self) -> str:
        return self.row.event_type

    @property
    def actor(self) -> str | None:
        return self.row.actor

    @property
    def event_time(self) -> int:
        return self.row.event_time

    @property
    def payload(self) -> Mapping[str, object]:
        return self.row.payload or {}
