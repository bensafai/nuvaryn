"""Approval compare-and-set rules, expiry and supersede.

The ledger's guarded UPDATE encodes the same guard. These functions decide which refusal a lost
compare-and-set reports, and they are the reference for the state machine tests.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

type ApprovalState = Literal["pending", "approved", "rejected", "expired"]
type ExpiredReason = Literal["timeout", "superseded"]
type ConflictReason = Literal["already_decided", "expired", "plan_hash_mismatch"]
type Decision = Literal["approve", "reject"]


class ApprovalConflict(Exception):
    """`cause` says why an approval is `expired`: its time ran out, or a newer run replaced it."""

    def __init__(self, reason: ConflictReason, cause: ExpiredReason | None = None) -> None:
        super().__init__(f"{reason} ({cause})" if cause else reason)
        self.reason: ConflictReason = reason
        self.cause: ExpiredReason | None = cause


@dataclass(frozen=True, slots=True)
class ApprovalSnapshot:
    state: ApprovalState
    expires_at: int
    plan_hash: str
    expired_reason: ExpiredReason | None = None
    decided_plan_hash: str | None = None
    decided_at: int | None = None


def new_approval(plan_hash: str, *, created_at: int, expiry: int) -> ApprovalSnapshot:
    return ApprovalSnapshot("pending", created_at + expiry, plan_hash)


def effective_state(approval: ApprovalSnapshot, now: int) -> ApprovalState:
    """A pending approval past its expiry is expired, swept or not."""
    if approval.state == "pending" and now >= approval.expires_at:
        return "expired"
    return approval.state


def refusal(approval: ApprovalSnapshot, plan_hash: str, now: int) -> ConflictReason | None:
    """Why a decision on `approval` with `plan_hash` at `now` is refused, or None."""
    if approval.state in ("approved", "rejected"):
        return "already_decided"
    if effective_state(approval, now) == "expired":
        return "expired"
    if plan_hash != approval.plan_hash:
        return "plan_hash_mismatch"
    return None


def decide(
    approval: ApprovalSnapshot, decision: Decision, plan_hash: str, now: int
) -> ApprovalSnapshot:
    reason = refusal(approval, plan_hash, now)
    if reason is not None:
        raise ApprovalConflict(reason)
    state: ApprovalState = "approved" if decision == "approve" else "rejected"
    return replace(approval, state=state, decided_plan_hash=plan_hash, decided_at=now)


def supersede(approval: ApprovalSnapshot) -> ApprovalSnapshot:
    """A newer plan for the same work item expires an older pending approval."""
    if approval.state != "pending":
        return approval
    return replace(approval, state="expired", expired_reason="superseded")


def expire(approval: ApprovalSnapshot, now: int) -> ApprovalSnapshot:
    """Optional sweep. Display only: the decision guard already refuses."""
    if effective_state(approval, now) != "expired" or approval.state != "pending":
        return approval
    return replace(approval, state="expired", expired_reason="timeout")
