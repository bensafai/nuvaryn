"""Governance & Approvals ports. Internal, not semver-stable."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Literal, NamedTuple, Protocol

from nuvaryn.governance.domain.approval import ApprovalConflict as ApprovalConflict
from nuvaryn.governance.domain.execution_policy import (
    AttemptKind,
    EffectClass,
    NextState,
    ReceiptStatus,
)
from nuvaryn.governance.domain.plan_hash import plan_hash as plan_hash
from nuvaryn.types import FencedRef, Micros


class DeciderIdentity(NamedTuple):
    """Rendered as `cli:<identity>` or `api:<token name>`."""

    channel: Literal["cli", "api"]
    name: str

    def __str__(self) -> str:
        return f"{self.channel}:{self.name}"


@dataclass(frozen=True, slots=True)
class ApprovalView:
    id: int
    state: Literal["pending", "approved", "rejected", "expired"]
    plan_hash: str
    decider: str | None
    decided_at: Micros | None


@dataclass(frozen=True, slots=True)
class ExecutionView:
    id: int
    state: str
    resolution: str | None


@dataclass(frozen=True, slots=True)
class ExecutionChange:
    """An execution that a write moved to a state the `action_executed` hook reports."""

    id: int
    action_type: str
    state: str
    external_ref: str | None = None


type Resolution = Literal["applied", "not_applied", "abandoned"]


class ApprovalService(Protocol):
    async def decide(
        self,
        approval_id: int,
        decision: Literal["approve", "reject"],
        plan_hash: str,
        decider: DeciderIdentity,
        reason: str | None,
    ) -> ApprovalView: ...

    async def resolve_reconciliation(
        self,
        execution_id: int,
        resolution: Resolution,
        decider: DeciderIdentity,
        reason: str | None,
    ) -> ExecutionView: ...


@dataclass(frozen=True, slots=True)
class NewExecution:
    """One `executions` row the approval CAS inserts."""

    action_index: int
    action_type: str
    effect_class: EffectClass
    idempotency_key: str
    max_attempts: int


class ApprovalRecord(Protocol):
    """The approval fields a decision needs. The ledger's approval row satisfies it."""

    @property
    def plan_id(self) -> int: ...
    @property
    def agent_name(self) -> str: ...
    @property
    def state(self) -> Literal["pending", "approved", "rejected", "expired"]: ...
    @property
    def expired_reason(self) -> Literal["timeout", "superseded"] | None: ...
    @property
    def expires_at(self) -> Micros: ...
    @property
    def plan_hash(self) -> str: ...
    @property
    def decided_plan_hash(self) -> str | None: ...
    @property
    def decided_at(self) -> Micros | None: ...
    @property
    def content(self) -> Mapping[str, object] | None: ...


class ApprovalSession(Protocol):
    """The approval writes of one ledger transaction."""

    async def approval(self, approval_id: int) -> ApprovalRecord:
        """Raises NotFound."""
        ...

    async def decide_approval(
        self,
        approval_id: int,
        state: Literal["approved", "rejected"],
        plan_hash: str,
        decider: str,
        reason: str | None,
        now: Micros,
        executions: Sequence[NewExecution],
    ) -> None:
        """Guarded CAS plus every execution row, all or nothing. Zero rows: LedgerConflict."""
        ...

    async def resolve_execution(
        self,
        execution_id: int,
        resolution: Resolution,
        decider: str,
        reason: str | None,
        now: Micros,
    ) -> tuple[ExecutionView, Sequence[ExecutionChange]]:
        """The execution and everything that reached an end state with it.

        CAS from `reconciliation_required`, `abandoned` also from `pending` and from a lost
        `in_progress`. Raises NotFound or LedgerConflict."""
        ...


class ApprovalLedger(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[ApprovalSession]: ...


@dataclass(frozen=True, slots=True)
class ClaimedExecution:
    """An execution claimed with a fresh fencing token, with what its next attempt needs."""

    ref: FencedRef
    agent_name: str
    action_type: str
    effect_class: EffectClass
    idempotency_key: str
    params: Mapping[str, object]
    plan_hash: str
    attempt_count: int
    max_attempts: int
    last_status: ReceiptStatus | None  # receipt of the latest attempt
    orphan_attempt_id: int | None  # latest attempt without a receipt: its outcome is unknown
    orphan_kind: AttemptKind | None
    open_outcome: bool  # an earlier attempt may have taken effect, and nobody has settled it


@dataclass(frozen=True, slots=True)
class Receipt:
    status: ReceiptStatus
    external_ref: str | None = None
    error: str | None = None
    retry_after_s: float | None = None  # lower bound for the next attempt, not stored


class ExecutionSession(Protocol):
    """The executor writes of one ledger transaction, all fenced."""

    async def claim_next_execution(
        self,
        worker: str,
        now: Micros,
        lease_until: Micros,
        *,
        actions: Collection[tuple[str, str]] | None = None,
    ) -> ClaimedExecution | None:
        """`actions`: the (agent, action type) pairs this worker can run. Others stay untouched."""
        ...

    async def begin_attempt(
        self, ref: FencedRef, kind: AttemptKind, now: Micros
    ) -> tuple[int, int]:
        """Transaction A: attempt row and attempt_count + 1. Returns (attempt id, attempt no)."""
        ...

    async def finish_attempt(
        self,
        ref: FencedRef,
        attempt_id: int,
        receipt: Receipt,
        state: NextState,
        next_retry_at: Micros | None,
        now: Micros,
    ) -> Sequence[ExecutionChange]:
        """Transaction B: the receipt and the transition it causes. `failed` also ends every later
        pending action of the plan as skipped_precondition. Returns those."""
        ...

    async def skip_precondition(
        self, ref: FencedRef, reason: str, now: Micros
    ) -> Sequence[ExecutionChange]:
        """This action and every later pending one of the plan become skipped_precondition. Returns
        the later ones."""
        ...

    async def require_reconciliation(self, ref: FencedRef, reason: str, now: Micros) -> None:
        """This action waits for an operator, the later ones of its plan stay blocked."""
        ...

    async def heartbeat_execution(self, ref: FencedRef, lease_until: Micros) -> None:
        """Extends the lease of an in-progress execution. Raises StaleFencingToken when lost."""
        ...

    async def release_execution(self, ref: FencedRef, now: Micros) -> None:
        """Worker shutdown: the lease expires at `now`, the execution stays in_progress."""
        ...


class ExecutionLedger(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[ExecutionSession]: ...


class ReadClient(Protocol):
    """Exposes no write operation. Each integration ships one concrete read client."""


class ExecutionContext(NamedTuple):
    idempotency_key: str
    attempt_no: int
    plan_hash: str
    deadline: Micros  # external-call timeout


@dataclass(frozen=True, slots=True)
class PreconditionResult:
    ok: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Success:
    external_ref: str | None


@dataclass(frozen=True, slots=True)
class RetryableFailure:
    error: str
    retry_after_s: float | None = None  # wait at least this long, e.g. a rate limit's answer


@dataclass(frozen=True, slots=True)
class PermanentFailure:
    error: str


@dataclass(frozen=True, slots=True)
class Ambiguous:
    error: str


type SendResult = Success | RetryableFailure | PermanentFailure | Ambiguous


@dataclass(frozen=True, slots=True)
class Applied:
    ref: str | None


@dataclass(frozen=True, slots=True)
class NotApplied:
    pass


@dataclass(frozen=True, slots=True)
class Undetermined:
    error: str
    retry_after_s: float | None = None  # wait at least this long, e.g. a rate limit's answer


type ReconcileResult = Applied | NotApplied | Undetermined


class ExecutorAdapter[ParamsT](Protocol):
    action_type: str

    async def check_preconditions(
        self, params: ParamsT, ctx: ExecutionContext
    ) -> PreconditionResult | RetryableFailure: ...  # RetryableFailure: could not be evaluated
    async def send(self, params: ParamsT, ctx: ExecutionContext) -> SendResult: ...
    # Required iff effect_class == "reconcilable"; registration fails otherwise.
    async def reconcile(self, params: ParamsT, ctx: ExecutionContext) -> ReconcileResult: ...
