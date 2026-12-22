"""Dispatch decisions."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass

from nuvaryn.ingestion.domain.events import AgentOutcome, EventState, GuardEvent

# Precedence of agent outcomes when deriving the event's single outcome.
_PRECEDENCE: tuple[AgentOutcome, ...] = ("dispatched", "coalesced", "capped", "skipped_guard")


@dataclass(frozen=True, slots=True)
class AgentDecision:
    outcome: AgentOutcome
    joins_run: bool  # the agent row references the active run
    reason: str


def unbound_reason(target: str | None, enabled: Collection[str]) -> str | None:
    """Why a manual event binds no agent, None when it binds `target`: every enabled agent
    is manually dispatchable."""
    if target is None:
        return "manual event has no target agent"
    if target not in enabled:
        return f"agent {target!r} is not enabled"
    return None


def self_authored_reason(
    actor: str | None, bot_identities: Collection[str], *, enabled: bool
) -> str | None:
    """Why the event is dropped as the runtime's own, None when it is kept.

    Logins compare without case, as GitHub treats them."""
    if enabled and actor is not None and actor.casefold() in {b.casefold() for b in bot_identities}:
        return f"actor {actor!r} is a bot identity of this source instance"
    return None


def evaluate_guard(
    guard: Callable[[GuardEvent], bool] | None, event: GuardEvent
) -> AgentDecision | None:
    """Guard step of dispatch: `skipped_guard` when the guard says no or raises, None to go on."""
    if guard is None:
        return None
    try:
        passed = guard(event)
        if inspect.iscoroutine(passed):  # never awaited here, and a coroutine is always true
            passed.close()
            raise TypeError("the guard is async")
        passed = bool(passed)
    except Exception:  # a broken guard skips this agent only, never the whole event
        return AgentDecision("skipped_guard", joins_run=False, reason="guard_error")
    if not passed:
        return AgentDecision("skipped_guard", joins_run=False, reason="guard returned false")
    return None


def agent_decision(
    active_state: str | None, *, capped: bool = False, coalescing: bool = True
) -> AgentDecision:
    """Active-run, coalescing and cap steps for an item whose active run is in `active_state`."""
    if active_state == "running":
        return AgentDecision("coalesced", joins_run=False, reason="pending for follow-up")
    if active_state is not None and not coalescing:
        reason = "pending for follow-up, coalescing disabled"
        return AgentDecision("coalesced", joins_run=False, reason=reason)
    if active_state is not None:
        return AgentDecision("coalesced", joins_run=True, reason=f"joined {active_state} run")
    if capped:
        return AgentDecision("capped", joins_run=False, reason="daily run cap reached")
    return AgentDecision("dispatched", joins_run=False, reason="new run queued")


def event_outcome(outcomes: Mapping[str, AgentOutcome]) -> tuple[EventState, str]:
    state: EventState = next(o for o in _PRECEDENCE if o in outcomes.values())
    return state, ", ".join(f"{agent}={o}" for agent, o in sorted(outcomes.items()))
