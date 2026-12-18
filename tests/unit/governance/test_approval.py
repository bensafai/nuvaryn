"""Approval state machine as a Hypothesis machine."""

from __future__ import annotations

from typing import Literal

import pytest
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule

from nuvaryn.governance.domain.approval import (
    ApprovalConflict,
    ApprovalSnapshot,
    decide,
    effective_state,
    expire,
    new_approval,
    supersede,
)

HASH = "sha256:aa"
EXPIRY = 1_000


class ApprovalMachine(RuleBasedStateMachine):
    approval: ApprovalSnapshot
    now: int
    decided: ApprovalSnapshot | None

    @initialize()
    def create(self) -> None:
        self.now = 0
        self.approval = new_approval(HASH, created_at=0, expiry=EXPIRY)
        self.decided = None
        assert (self.approval.state, self.approval.expires_at) == ("pending", EXPIRY)

    @rule(dt=st.integers(min_value=0, max_value=600))
    def tick(self, dt: int) -> None:
        self.now += dt

    @rule(
        decision=st.sampled_from(["approve", "reject"]),
        right_hash=st.booleans(),
    )
    def decide(self, decision: Literal["approve", "reject"], right_hash: bool) -> None:
        before = self.approval
        given = HASH if right_hash else "sha256:bb"
        if before.state in ("approved", "rejected"):
            expected = "already_decided"
        elif effective_state(before, self.now) == "expired":
            expected = "expired"
        elif not right_hash:
            expected = "plan_hash_mismatch"
        else:
            expected = None
        if expected is not None:
            with pytest.raises(ApprovalConflict) as refused:
                decide(before, decision, given, self.now)
            assert refused.value.reason == expected
            return
        self.approval = decide(before, decision, given, self.now)
        assert self.approval.state == ("approved" if decision == "approve" else "rejected")
        assert self.approval.decided_plan_hash == HASH
        self.decided = self.approval

    @rule()
    def superseded_by_newer_plan(self) -> None:
        before = self.approval
        self.approval = supersede(before)
        if before.state == "pending":
            assert (self.approval.state, self.approval.expired_reason) == ("expired", "superseded")
        else:
            assert self.approval == before

    @rule()
    def sweep(self) -> None:
        before = self.approval
        self.approval = expire(before, self.now)
        if before.state == "pending" and self.now >= before.expires_at:
            assert (self.approval.state, self.approval.expired_reason) == ("expired", "timeout")
        else:
            assert self.approval == before

    @invariant()
    def decided_approvals_never_change(self) -> None:
        if self.decided is not None:
            assert self.approval == self.decided

    @invariant()
    def expired_reason_iff_expired(self) -> None:
        assert (self.approval.state == "expired") == (self.approval.expired_reason is not None)

    @invariant()
    def pending_past_expiry_reads_as_expired(self) -> None:
        if self.approval.state == "pending" and self.now >= self.approval.expires_at:
            assert effective_state(self.approval, self.now) == "expired"


TestApprovalMachine = ApprovalMachine.TestCase


def test_expiry_boundary_is_exclusive() -> None:
    approval = new_approval(HASH, created_at=0, expiry=EXPIRY)

    assert decide(approval, "approve", HASH, EXPIRY - 1).state == "approved"
    with pytest.raises(ApprovalConflict, match="expired"):
        decide(approval, "approve", HASH, EXPIRY)


def test_decided_approval_does_not_expire() -> None:
    approved = decide(new_approval(HASH, created_at=0, expiry=EXPIRY), "approve", HASH, 1)

    assert effective_state(approved, EXPIRY * 10) == "approved"
    assert expire(approved, EXPIRY * 10) == approved


def test_swept_approval_refuses_as_expired() -> None:
    swept = expire(new_approval(HASH, created_at=0, expiry=EXPIRY), EXPIRY)

    with pytest.raises(ApprovalConflict, match="expired"):
        decide(swept, "approve", HASH, EXPIRY)
