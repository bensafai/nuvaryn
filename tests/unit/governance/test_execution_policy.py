"""Effect-class outcome table, attempt kind and backoff."""

from __future__ import annotations

import pytest

from nuvaryn.governance.domain.execution_policy import (
    EFFECT_CLASSES,
    RECEIPT_STATUSES,
    EffectClass,
    ReceiptStatus,
    after_outcome,
    attempt_kind,
    backoff_s,
)

BELOW, LIMIT = 2, 5

# (effect class, receipt status) -> (next state below the limit, next state at the limit)
TABLE: dict[tuple[EffectClass, ReceiptStatus], tuple[str, str]] = {}
for effect in EFFECT_CLASSES:
    TABLE[effect, "success"] = ("succeeded", "succeeded")
    TABLE[effect, "permanent_failure"] = ("failed", "failed")
    TABLE[effect, "retryable_failure"] = ("pending", "failed")
TABLE["idempotent", "ambiguous"] = ("pending", "failed")
TABLE["reconcilable", "ambiguous"] = ("pending", "pending")  # one reconcile past the limit
TABLE["unsafe", "ambiguous"] = ("reconciliation_required", "reconciliation_required")
TABLE["reconcilable", "reconciled_applied"] = ("succeeded", "succeeded")
TABLE["reconcilable", "reconciled_not_applied"] = ("pending", "failed")
TABLE["reconcilable", "reconcile_undetermined"] = ("pending", "reconciliation_required")


@pytest.mark.parametrize(("effect", "status"), sorted(TABLE))
def test_outcome_table(effect: EffectClass, status: ReceiptStatus) -> None:
    below, at_limit = TABLE[effect, status]

    assert after_outcome(effect, status, attempt_count=BELOW, max_attempts=LIMIT) == below
    assert after_outcome(effect, status, attempt_count=LIMIT, max_attempts=LIMIT) == at_limit


@pytest.mark.parametrize(
    ("status", "state"),
    [
        ("reconciled_applied", "succeeded"),
        ("reconciled_not_applied", "reconciliation_required"),
        ("reconcile_undetermined", "reconciliation_required"),
        ("ambiguous", "reconciliation_required"),  # a send the operator allowed past the limit
    ],
)
def test_the_reconcile_past_the_limit_never_leads_to_another_send(
    status: ReceiptStatus, state: str
) -> None:
    assert (
        after_outcome("reconcilable", status, attempt_count=LIMIT + 1, max_attempts=LIMIT) == state
    )


def test_reconciliation_required_only_for_unsafe_or_undetermined_reconcilable() -> None:
    required = {
        (effect, status)
        for effect in EFFECT_CLASSES
        for status in RECEIPT_STATUSES
        if (effect, status) in TABLE
        and "reconciliation_required"
        in (
            after_outcome(effect, status, attempt_count=n, max_attempts=LIMIT)
            for n in (BELOW, LIMIT, LIMIT + 1)
        )
    }

    assert required == {
        ("unsafe", "ambiguous"),
        ("reconcilable", "ambiguous"),
        ("reconcilable", "reconciled_not_applied"),
        ("reconcilable", "reconcile_undetermined"),
    }


def test_reconcile_statuses_are_refused_for_other_effect_classes() -> None:
    with pytest.raises(ValueError, match="reconcilable"):
        after_outcome("idempotent", "reconciled_applied", attempt_count=1, max_attempts=LIMIT)


@pytest.mark.parametrize(
    ("effect", "last", "kind"),
    [
        ("reconcilable", None, "send"),
        ("reconcilable", "ambiguous", "reconcile"),
        ("reconcilable", "reconcile_undetermined", "reconcile"),
        ("reconcilable", "reconciled_not_applied", "send"),
        ("reconcilable", "retryable_failure", "send"),
        ("idempotent", "ambiguous", "send"),
        ("unsafe", "ambiguous", "send"),
    ],
)
def test_attempt_kind(effect: EffectClass, last: ReceiptStatus | None, kind: str) -> None:
    assert attempt_kind(effect, last) == kind


def test_backoff_doubles_from_the_base_up_to_the_cap() -> None:
    assert [backoff_s(n, base=2, cap=20) for n in range(1, 6)] == [2, 4, 8, 16, 20]


def test_backoff_needs_a_counted_attempt() -> None:
    with pytest.raises(ValueError, match="attempt"):
        backoff_s(0, base=2, cap=20)
