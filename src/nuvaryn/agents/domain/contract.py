"""The agent contract: one frozen declaration per agent.

Dotted paths are plain strings here. They resolve only in the registration checks (NVR-A001), never
while a contract or the settings load.
"""

from __future__ import annotations

import hashlib
import json
import string
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cronsim import CronSim, CronSimError
from pydantic import BaseModel, ConfigDict, Field, field_validator

EffectClass = Literal["idempotent", "reconcilable", "unsafe"]
PositiveInt = Annotated[int, Field(gt=0)]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Plan(BaseModel):
    """Base of every plan schema. Subclasses narrow `actions` to a union discriminated on `type`."""

    model_config = ConfigDict(frozen=True)

    conclusion: str
    actions: list[Any]


class WebhookTrigger(_Frozen):
    kind: Literal["webhook"]
    source: Literal["github"]
    event_types: list[str] = Field(min_length=1)


class ScheduleTrigger(_Frozen):
    kind: Literal["schedule"]
    name: str = Field(min_length=1)
    cron: str
    timezone: str = "UTC"

    @field_validator("cron")
    @classmethod
    def _cron_parses(cls, value: str) -> str:
        try:
            CronSim(value, datetime.now(UTC))
        except CronSimError as exc:
            raise ValueError(f"invalid cron expression {value!r}: {exc}") from exc
        return value

    @field_validator("timezone")
    @classmethod
    def _timezone_exists(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value


class ManualTrigger(_Frozen):
    kind: Literal["manual"]


TriggerBinding = Annotated[
    WebhookTrigger | ScheduleTrigger | ManualTrigger, Field(discriminator="kind")
]


class RunLimits(_Frozen):
    """Per-run bounds. Every limit is required, so worst case is always known."""

    max_requests: PositiveInt
    max_tool_calls: PositiveInt
    max_input_tokens: PositiveInt
    max_output_tokens: PositiveInt
    max_output_tokens_per_request: PositiveInt
    max_wall_time_s: PositiveInt
    worst_case_usd: Annotated[Decimal, Field(gt=0)]
    max_attempts: PositiveInt = 3


class ActionType(_Frozen):
    type: str = Field(min_length=1)
    params_schema: str
    effect_class: EffectClass = "unsafe"
    executor: str
    preconditions: bool = False


class AgentContract(_Frozen):
    schema_version: Literal[1]
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{1,62}$")
    version: str
    agent: str
    plan_schema: str
    deps_factory: str
    model_role: str
    embedding_role: str | None = None
    triggers: list[TriggerBinding] = Field(min_length=1)
    work_key: str
    guard: str | None = None
    limits: RunLimits
    actions: list[ActionType] = Field(min_length=1)
    approval: Literal["required"]
    reads: list[str]

    @field_validator("work_key")
    @classmethod
    def _work_key_parses(cls, value: str) -> str:
        list(string.Formatter().parse(value))  # raises ValueError on unbalanced braces
        return value

    @field_validator("actions")
    @classmethod
    def _action_types_unique(cls, value: list[ActionType]) -> list[ActionType]:
        duplicates = sorted(t for t, n in Counter(a.type for a in value).items() if n > 1)
        if duplicates:
            raise ValueError(f"duplicate action types: {', '.join(duplicates)}")
        return value


def canonical_json(data: Any) -> str:
    """Sorted keys, no whitespace, UTF-8."""
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def contract_hash(contract: AgentContract) -> str:
    digest = hashlib.sha256(canonical_json(contract.model_dump(mode="json")).encode("utf-8"))
    return f"sha256:{digest.hexdigest()}"


def contract_json_schema() -> dict[str, Any]:
    return AgentContract.model_json_schema()


def binds(contract: AgentContract, source: str, source_instance: str, event_type: str) -> bool:
    """Whether a webhook or schedule binding of the contract matches the event.

    A schedule event carries the schedule name as its source instance. Manual events bind through
    their target agent instead.
    """
    return any(
        (isinstance(t, WebhookTrigger) and t.source == source and event_type in t.event_types)
        or (isinstance(t, ScheduleTrigger) and source == "schedule" and t.name == source_instance)
        for t in contract.triggers
    )
