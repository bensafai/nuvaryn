"""Trigger events as they enter the system."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from nuvaryn.types import Micros

type Source = Literal["github", "schedule", "manual"]

# trigger_events.state. `received` is the only non-final state.
type EventState = Literal[
    "received",
    "dispatched",
    "coalesced",
    "skipped_guard",
    "capped",
    "dropped_self_authored",
    "dropped_unbound",
]
# trigger_event_agents.outcome, one row per bound agent.
type AgentOutcome = Literal["dispatched", "coalesced", "skipped_guard", "capped"]


@dataclass(frozen=True, slots=True)
class IncomingEvent:
    source: Source
    source_instance: str
    delivery_id: str
    event_type: str
    actor: str | None
    event_time: Micros
    payload: Mapping[str, object]
    target_agent: str | None
    trace_id: str


@dataclass(frozen=True, slots=True)
class Stored:
    id: int


@dataclass(frozen=True, slots=True)
class Duplicate:
    id: int


type StoreResult = Stored | Duplicate


@dataclass(frozen=True, slots=True)
class VerifiedDelivery:
    """A webhook delivery whose signature matched one configured secret."""

    delivery_id: str
    event_name: str  # the source's own event header, e.g. GitHub `issues`
    received_at: Micros


class UnstorablePayload(ValueError):
    """The payload has no JSON form a database accepts (NaN, infinity, extreme nesting)."""


class InvalidSignature(Exception):
    """Missing, malformed or non-matching signature. The endpoint answers 401, stores nothing."""


@dataclass(frozen=True, slots=True)
class GuardEvent:
    """What a guard sees of one event."""

    source: str
    source_instance: str
    event_type: str
    actor: str | None
    event_time: Micros
    payload: Mapping[str, object]

    def __post_init__(self) -> None:
        # shortcut: read-only at the top level only, nested objects stay mutable; deep-freeze
        # if a guard is ever found mutating the payload of another agent's evaluation.
        object.__setattr__(self, "payload", MappingProxyType(dict(self.payload)))
