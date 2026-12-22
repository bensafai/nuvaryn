"""In-process lifecycle hooks.

Fired only after the transaction recording the fact has committed. Delivery is at most once per
process: a crash between commit and call loses the call. A failing or slow hook is logged and
never changes the outcome of the operation it observes.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, get_args

import anyio

type HookName = Literal[
    "event_received",
    "event_dropped",
    "run_dispatched",
    "plan_proposed",
    "approval_decided",
    "action_executed",
    "run_failed",
]
HOOK_NAMES: tuple[HookName, ...] = get_args(HookName.__value__)

type Handler = Callable[[Any], Awaitable[None]]

_log = logging.getLogger(__name__)
_handlers: dict[str, list[Handler]] = {}
_timeout_s = 5.0


@dataclass(frozen=True, slots=True)
class EventReceived:
    name: ClassVar[HookName] = "event_received"
    event_id: int
    source: str
    delivery_id: str
    event_type: str


@dataclass(frozen=True, slots=True)
class EventDropped:
    name: ClassVar[HookName] = "event_dropped"
    event_id: int
    outcome: str
    reason: str


@dataclass(frozen=True, slots=True)
class RunDispatched:
    name: ClassVar[HookName] = "run_dispatched"
    run_id: int
    agent: str
    work_key: str
    event_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class PlanProposed:
    name: ClassVar[HookName] = "plan_proposed"
    run_id: int
    approval_id: int
    plan_hash: str
    expires_at: int
    action_summary: tuple[str, ...]  # the action types, in plan order


@dataclass(frozen=True, slots=True)
class ApprovalDecided:
    name: ClassVar[HookName] = "approval_decided"
    approval_id: int
    decision: str
    decider: str
    plan_hash: str


@dataclass(frozen=True, slots=True)
class ActionExecuted:
    name: ClassVar[HookName] = "action_executed"
    execution_id: int
    action_type: str
    state: str
    external_ref: str | None


@dataclass(frozen=True, slots=True)
class RunFailed:
    name: ClassVar[HookName] = "run_failed"
    run_id: int
    state: str
    reason: str | None


type HookEvent = (
    EventReceived
    | EventDropped
    | RunDispatched
    | PlanProposed
    | ApprovalDecided
    | ActionExecuted
    | RunFailed
)


def on(name: HookName) -> Callable[[Handler], Handler]:
    """Register an async handler for `name`, by decorator in the `hooks.module` module."""
    if name not in HOOK_NAMES:
        raise ValueError(f"unknown hook {name!r}, expected one of {', '.join(HOOK_NAMES)}")

    def register(handler: Handler) -> Handler:
        _handlers.setdefault(name, []).append(handler)
        return handler

    return register


def configure(module: str | None, *, timeout_s: float) -> None:
    """At worker and API start and before a CLI decision: set the timeout, import the project's
    hook module once."""
    global _timeout_s
    _timeout_s = timeout_s
    if module:
        importlib.import_module(module)


def reset() -> None:
    """Drop every handler and restore the default timeout (tests)."""
    global _timeout_s
    _handlers.clear()
    _timeout_s = 5.0


async def fire(event: HookEvent) -> None:
    """Call every handler of the event's hook. Call only after the fact has committed."""
    for handler in _handlers.get(event.name, ()):
        label = getattr(handler, "__name__", repr(handler))
        try:
            with anyio.fail_after(_timeout_s):
                await handler(event)
        except TimeoutError:
            _log.warning(
                "hook %s for %s timed out after %s s: %r", label, event.name, _timeout_s, event
            )
        except Exception:
            _log.warning("hook %s for %s failed: %r", label, event.name, event, exc_info=True)


async def fire_all(events: Iterable[HookEvent]) -> None:
    for event in events:
        await fire(event)
