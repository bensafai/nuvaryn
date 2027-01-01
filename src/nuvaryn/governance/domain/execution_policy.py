"""Effect-class outcome table and backoff.

An attempt without a receipt on reclaim is handled as `ambiguous`.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal, get_args

type EffectClass = Literal["idempotent", "reconcilable", "unsafe"]
type ReceiptStatus = Literal[
    "success",
    "retryable_failure",
    "permanent_failure",
    "ambiguous",
    "reconciled_applied",
    "reconciled_not_applied",
    "reconcile_undetermined",
]
type NextState = Literal["succeeded", "pending", "failed", "reconciliation_required"]
type AttemptKind = Literal["send", "reconcile"]

EFFECT_CLASSES: tuple[EffectClass, ...] = get_args(EffectClass.__value__)
RECEIPT_STATUSES: tuple[ReceiptStatus, ...] = get_args(ReceiptStatus.__value__)
_RECONCILE: frozenset[ReceiptStatus] = frozenset(
    {"reconciled_applied", "reconciled_not_applied", "reconcile_undetermined"}
)


def after_outcome(
    effect: EffectClass,
    status: ReceiptStatus,
    *,
    attempt_count: int,
    max_attempts: int,
    sent: bool = True,
) -> NextState:
    """The execution state after an attempt with `status`. `attempt_count` includes it.

    An ambiguous last send of a reconcilable action stays pending for one reconcile past the limit.
    That reconcile only reads, and nothing is sent after it without an operator.

    A send past the limit is one an operator allowed. If it never started (`sent` is false), the
    operator decides again."""
    if status in _RECONCILE and effect != "reconcilable":
        raise ValueError(f"{status} is only possible for reconcilable actions, not {effect}")
    exhausted = attempt_count >= max_attempts
    past_limit = attempt_count > max_attempts
    match status:
        case "success" | "reconciled_applied":
            return "succeeded"
        case "permanent_failure":
            return "failed"
        case "reconciled_not_applied" if past_limit:
            return "reconciliation_required"
        case "retryable_failure" if past_limit and not sent:
            return "reconciliation_required"
        case "retryable_failure" | "reconciled_not_applied":
            return "failed" if exhausted else "pending"
        case "ambiguous" if effect == "unsafe":
            return "reconciliation_required"  # no automatic retry
        case "ambiguous" if effect == "idempotent":
            return "failed" if exhausted else "pending"
        case "ambiguous":
            return "reconciliation_required" if past_limit else "pending"  # reconciled next
        case "reconcile_undetermined":
            # reconcilable: the effect may exist, so never `failed` while undetermined
            return "reconciliation_required" if exhausted else "pending"


def attempt_kind(effect: EffectClass, last: ReceiptStatus | None) -> AttemptKind:
    """A reconcilable action reconciles before it sends again after an undetermined outcome."""
    undetermined = last in ("ambiguous", "reconcile_undetermined")
    return "reconcile" if effect == "reconcilable" and undetermined else "send"


def open_outcome(
    history: Iterable[tuple[int, ReceiptStatus | None]], resolved_attempt: int | None
) -> bool:
    """Whether an effect may exist that nobody confirmed. `history`: attempt number and receipt
    status (None: no receipt) in order. `resolved_attempt`: the last one an operator settled.

    A definitive failure of a later attempt says nothing about the earlier ambiguous one."""
    is_open = False
    for attempt_no, status in history:
        if resolved_attempt is not None and attempt_no <= resolved_attempt:
            continue
        if status in (None, "ambiguous", "reconcile_undetermined"):
            is_open = True
        elif status == "reconciled_not_applied":
            is_open = False
    return is_open


def backoff_s(attempt_count: int, *, base: float, cap: float) -> float:
    """Deterministic exponential backoff after the `attempt_count`-th attempt (no jitter)."""
    if attempt_count < 1:
        raise ValueError(f"backoff needs a counted attempt, got {attempt_count}")
    return min(base * 2 ** (attempt_count - 1), cap)
