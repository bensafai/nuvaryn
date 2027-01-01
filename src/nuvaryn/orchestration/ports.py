"""Run Orchestration & Ledger ports. Internal, not semver-stable.

Row and command types are frozen dataclasses mirroring the ledger tables. Later versions add
fields and methods, never change existing ones.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Literal, Protocol

from nuvaryn.orchestration.domain.budget import budget_day as budget_day
from nuvaryn.orchestration.domain.run_states import AGENT_NOT_ENABLED as AGENT_NOT_ENABLED
from nuvaryn.orchestration.domain.run_states import (
    CEILING_UNENFORCEABLE as CEILING_UNENFORCEABLE,
)
from nuvaryn.orchestration.domain.run_states import METERING_REFUSED as METERING_REFUSED
from nuvaryn.orchestration.domain.run_states import OUTPUT_VALIDATION as OUTPUT_VALIDATION
from nuvaryn.orchestration.domain.run_states import UNHANDLED_ERROR as UNHANDLED_ERROR
from nuvaryn.orchestration.domain.run_states import usage_limit_reason as usage_limit_reason
from nuvaryn.orchestration.domain.work_item import (
    WorkItemRules as WorkItemRules,
)
from nuvaryn.orchestration.domain.work_item import (
    WorkItemState as WorkItemState,
)
from nuvaryn.orchestration.domain.work_item import admit as admit
from nuvaryn.orchestration.domain.work_item import is_capped as is_capped
from nuvaryn.types import (
    BudgetDay,
    CallActuals,
    FencedRef,
    Micros,
    NewCallRecord,
    UsdNanos,
)

type RunState = Literal[
    "queued", "budget_blocked", "running", "proposed", "completed_noop", "failed", "failed_limit"
]
type EventState = Literal[
    "received",
    "dispatched",
    "coalesced",
    "skipped_guard",
    "capped",
    "dropped_self_authored",
    "dropped_unbound",
]
type AgentOutcomeKind = Literal["dispatched", "coalesced", "skipped_guard", "capped"]


class Clock(Protocol):
    def now(self) -> Micros: ...
    async def sleep_until(self, t: Micros) -> None: ...


@dataclass(frozen=True, slots=True)
class TriggerEventRow:
    id: int
    source: str
    source_instance: str
    delivery_id: str
    event_type: str
    actor: str | None
    event_time: Micros
    received_at: Micros
    target_agent: str | None
    payload: Mapping[str, object] | None
    state: EventState
    outcome_reason: str | None
    outcome_at: Micros | None
    trace_id: str
    content_pruned_at: Micros | None


@dataclass(frozen=True, slots=True)
class WorkItemRow:
    id: int
    agent_name: str
    work_key: str
    pending_version: int
    processed_version: int
    last_run_started_at: Micros | None
    runs_day: BudgetDay | None
    runs_today: int
    created_at: Micros


@dataclass(frozen=True, slots=True)
class RunRow:
    id: int
    work_item_id: int
    agent_name: str
    state: RunState
    failure_reason: str | None
    contract_hash: str
    contract_version: str
    worst_case_nanos: UsdNanos
    max_attempts: int
    attempt_count: int
    fencing_token: int
    lease_owner: str | None
    lease_expires_at: Micros | None
    not_before: Micros
    blocked_day: BudgetDay | None
    input_version: int | None
    trace_id: str
    created_at: Micros
    started_at: Micros | None
    ended_at: Micros | None


@dataclass(frozen=True, slots=True)
class LostRun:
    """A run whose attempt was lost: requeued (`failure_reason` None) or failed."""

    run_id: int
    failure_reason: str | None


@dataclass(frozen=True, slots=True)
class RunStateRow:
    run_id: int
    from_state: str | None
    to_state: str
    reason: str | None
    attempt_no: int | None
    fencing_token: int | None
    actor: str
    at: Micros


@dataclass(frozen=True, slots=True)
class CallRecordRow:
    id: int
    attempt_no: int
    kind: str
    role: str
    chain_index: int
    provider: str
    model: str
    answered_provider: str | None
    answered_model: str | None
    state: str
    input_tokens: int | None
    output_tokens: int | None
    worst_case_nanos: UsdNanos
    actual_nanos: UsdNanos | None
    price_estimated: bool
    error: str | None
    opened_at: Micros
    closed_at: Micros | None


@dataclass(frozen=True, slots=True)
class PlanRow:
    id: int
    plan_hash: str
    action_count: int
    conclusion: str | None
    content: Mapping[str, object] | None
    content_pruned_at: Micros | None
    created_at: Micros


@dataclass(frozen=True, slots=True)
class ReceiptRow:
    status: str
    external_ref: str | None
    error: str | None
    recorded_at: Micros


@dataclass(frozen=True, slots=True)
class AttemptRow:
    attempt_no: int
    kind: str
    fencing_token: int
    started_at: Micros
    receipt: ReceiptRow | None


@dataclass(frozen=True, slots=True)
class ResolutionRow:
    """One operator decision. It settles the attempts up to `attempt_no`."""

    attempt_no: int
    resolution: Literal["applied", "not_applied", "abandoned"]
    decider: str
    reason: str | None
    resolved_at: Micros


@dataclass(frozen=True, slots=True)
class ExecutionDetail:
    execution: ExecutionRow
    attempts: Sequence[AttemptRow]
    resolutions: Sequence[ResolutionRow]


@dataclass(frozen=True, slots=True)
class RunDetail:
    """Everything `nvrn runs show` lists for one run.

    Pruned content is None with `content_pruned_at` set."""

    run: RunRow
    history: Sequence[RunStateRow]
    inputs: Sequence[TriggerEventRow]
    calls: Sequence[CallRecordRow]
    cost_nanos: UsdNanos
    plan: PlanRow | None
    approval: ApprovalRow | None
    executions: Sequence[ExecutionDetail]


@dataclass(frozen=True, slots=True)
class ApprovalRow:
    id: int
    plan_id: int
    run_id: int
    work_item_id: int
    agent_name: str
    work_key: str
    state: Literal["pending", "approved", "rejected", "expired"]
    expired_reason: Literal["timeout", "superseded"] | None
    expires_at: Micros
    plan_hash: str
    decider: str | None
    decided_plan_hash: str | None
    decision_reason: str | None
    decided_at: Micros | None
    created_at: Micros
    conclusion: str | None
    content: Mapping[str, object] | None


@dataclass(frozen=True, slots=True)
class ExecutionRow:
    id: int
    approval_id: int
    plan_id: int
    action_index: int
    action_type: str
    effect_class: Literal["idempotent", "reconcilable", "unsafe"]
    idempotency_key: str
    state: Literal[
        "pending",
        "in_progress",
        "succeeded",
        "failed",
        "reconciliation_required",
        "skipped_precondition",
    ]
    attempt_count: int
    max_attempts: int
    next_retry_at: Micros
    fencing_token: int
    outcome_reason: str | None
    external_ref: str | None
    resolution: str | None
    updated_at: Micros


@dataclass(frozen=True, slots=True)
class NewRun:
    work_item_id: int
    agent_name: str
    contract_hash: str
    contract_version: str
    worst_case_nanos: UsdNanos
    max_attempts: int
    not_before: Micros
    trace_id: str
    actor: str
    input_version: int | None = None  # None: takes every event pending at the first claim


@dataclass(frozen=True, slots=True)
class AgentOutcome:
    """One `trigger_event_agents` row: the dispatch decision for one agent."""

    event_id: int
    agent_name: str
    work_key: str
    work_item_id: int | None
    item_version: int | None
    outcome: AgentOutcomeKind
    reason: str
    run_id: int | None


@dataclass(frozen=True, slots=True)
class Claimed:
    run: RunRow
    attempt_no: int
    fencing_token: int
    reservation_id: int
    inputs: Sequence[TriggerEventRow]


@dataclass(frozen=True, slots=True)
class Blocked:
    run_id: int


@dataclass(frozen=True, slots=True)
class Nothing:
    pass


# LostRun: the run's worst case is above the whole daily cap, it ended `failed_limit`
type ClaimResult = Claimed | Blocked | LostRun | Nothing


@dataclass(frozen=True, slots=True)
class NewPlan:
    schema_version: str
    plan_hash: str
    action_count: int
    conclusion: str | None
    content: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class RunResult:
    """Outcome written by the fenced run end transaction."""

    state: Literal["proposed", "completed_noop", "failed", "failed_limit"]
    attempt_no: int
    failure_reason: str | None = None
    plan: NewPlan | None = None
    approval_expires_at: Micros | None = None


@dataclass(frozen=True, slots=True)
class RunEndEffects:
    plan_id: int | None = None
    approval_id: int | None = None
    superseded_approval_ids: Sequence[int] = field(default_factory=tuple[int, ...])
    follow_up_run_id: int | None = None
    settled_nanos: UsdNanos = 0


@dataclass(frozen=True, slots=True)
class PruneCounts:
    events: int = 0
    transcripts: int = 0
    plans: int = 0


class DispatchSession(Protocol):
    """The dispatch writes of `LedgerSession`, all a dispatcher may use."""

    async def next_received_events(
        self, limit: int, after: int = 0
    ) -> Sequence[TriggerEventRow]: ...  # oldest first, ids above `after`
    async def upsert_work_item(self, agent: str, work_key: str) -> WorkItemRow: ...
    async def bump_pending_version(self, work_item_id: int) -> int: ...
    async def active_run(self, work_item_id: int) -> RunRow | None: ...
    async def create_run(self, spec: NewRun) -> int | None: ...
    async def record_agent_outcome(self, row: AgentOutcome) -> None: ...
    async def count_run(self, work_item_id: int, day: BudgetDay, runs_today: int) -> None: ...
    async def set_event_outcome(
        self, event_id: int, state: str, reason: str, at: Micros
    ) -> None: ...


class RunSession(Protocol):
    """The claim, lease and settlement writes of `LedgerSession`, all a run loop may use."""

    async def claim_next_run(
        self, worker: str, now: Micros, lease_until: Micros, day: BudgetDay, cap: UsdNanos
    ) -> ClaimResult: ...
    async def recover_expired_runs(self, now: Micros, limit: int) -> Sequence[LostRun]: ...
    async def heartbeat_run(self, ref: FencedRef, lease_until: Micros) -> None: ...
    async def release_run(self, ref: FencedRef, reason: str) -> LostRun: ...
    async def open_call_record(self, ref: FencedRef, rec: NewCallRecord) -> int: ...
    async def close_call_record(self, call_id: int, actual: CallActuals) -> None: ...
    async def write_run_result(self, ref: FencedRef, result: RunResult) -> RunEndEffects: ...
    async def save_transcript(self, ref: FencedRef, messages_json: bytes) -> None: ...


class LedgerSession(DispatchSession, RunSession, Protocol):
    """One write transaction. SQLite: BEGIN IMMEDIATE. PostgreSQL: READ COMMITTED + row locks."""


class LedgerReader(Protocol):
    """Read-only queries for the CLI and the control API."""

    async def list_runs(
        self, *, state: str | None = None, agent: str | None = None, limit: int = 50
    ) -> Sequence[RunRow]: ...
    async def get_run_detail(self, run_id: int) -> RunDetail: ...
    async def list_approvals(
        self,
        *,
        state: str | None = None,
        agent: str | None = None,
        limit: int = 50,
        now: Micros | None = None,
    ) -> Sequence[ApprovalRow]: ...
    async def get_approval(self, approval_id: int) -> ApprovalRow: ...
    async def list_events(
        self, *, state: str | None = None, limit: int = 50
    ) -> Sequence[TriggerEventRow]: ...
    async def list_executions(
        self,
        *,
        state: str | None = None,
        approval_id: int | None = None,
        before: int | None = None,
        limit: int = 50,
    ) -> Sequence[ExecutionRow]: ...  # newest first


class DispatchLedger(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[DispatchSession]: ...


class RunLedger(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[RunSession]: ...


class HousekeepingSession(Protocol):
    async def expire_pending_approvals(self, now: Micros) -> Sequence[int]: ...
    async def catch_up_runs(self, limit: int) -> Sequence[int]: ...
    async def prune_content(
        self, now: Micros, days: int, *, dry_run: bool = False
    ) -> PruneCounts: ...  # rows cleared, or that would be with dry_run


class HousekeepingLedger(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[HousekeepingSession]: ...


class ProcessLeaseSession(Protocol):
    """Named process leases. The token fences renew and release."""

    async def acquire_process_lease(
        self, name: str, owner: str, now: Micros, until: Micros
    ) -> int | None: ...  # the new fencing token, None while another owner holds it
    async def renew_process_lease(
        self, name: str, token: int, until: Micros
    ) -> bool: ...  # False: the lease was taken over
    async def release_process_lease(self, name: str, token: int) -> None: ...


class ProcessLeaseLedger(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[ProcessLeaseSession]: ...


@dataclass(frozen=True, slots=True)
class AttemptOutcome:
    """What one agent attempt produced: the run end to write and the transcript to keep."""

    result: RunResult
    messages_json: bytes


class AttemptRunner(Protocol):
    async def run(self, claimed: Claimed) -> AttemptOutcome: ...  # StaleFencingToken: claim lost


class Ledger(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[LedgerSession]: ...
    def reader(self) -> AbstractAsyncContextManager[LedgerReader]: ...
    async def pending_migrations(self) -> Sequence[str]: ...
    @property
    def dialect(self) -> Literal["sqlite", "postgresql"]: ...
