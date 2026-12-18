"""Prune eligibility of ledger content."""

from __future__ import annotations

import pytest

from nuvaryn.orchestration.domain.retention import (
    CLEARED_COLUMNS,
    cutoff,
    event_content_prunable,
    plan_content_prunable,
    run_content_prunable,
)
from nuvaryn.orchestration.domain.run_states import ACTIVE, TERMINAL

DAY = 86_400_000_000
NOW = 100 * DAY
DAYS = 30


def test_cutoff_counts_whole_days_back() -> None:
    assert cutoff(NOW, DAYS) == NOW - 30 * DAY


@pytest.mark.parametrize("state", sorted(TERMINAL))
def test_terminal_runs_become_prunable_after_the_retention_period(state: str) -> None:
    ended = NOW - 30 * DAY
    assert run_content_prunable(state, ended, now=NOW, days=DAYS)
    assert not run_content_prunable(state, ended + 1, now=NOW, days=DAYS)


@pytest.mark.parametrize("state", sorted(ACTIVE))
def test_non_terminal_runs_are_never_prunable(state: str) -> None:
    assert not run_content_prunable(state, 0, now=NOW, days=DAYS)
    assert not run_content_prunable(state, None, now=NOW, days=DAYS)


def test_a_terminal_run_without_end_time_is_kept() -> None:
    assert not run_content_prunable("failed", None, now=NOW, days=DAYS)


def test_a_plan_follows_its_run_once_nothing_needs_its_parameters() -> None:
    assert plan_content_prunable(True, "rejected", ())
    assert plan_content_prunable(True, "approved", ("succeeded", "failed"))
    assert plan_content_prunable(True, None, ())
    assert not plan_content_prunable(False, "rejected", ())


def test_a_pending_approval_keeps_the_plan() -> None:
    assert not plan_content_prunable(True, "pending", ())


@pytest.mark.parametrize("held", ["pending", "in_progress", "reconciliation_required"])
def test_an_open_execution_keeps_the_plan(held: str) -> None:
    assert not plan_content_prunable(True, "approved", ("succeeded", held))


def test_events_become_prunable_after_their_final_outcome() -> None:
    assert event_content_prunable(NOW - 30 * DAY, (), now=NOW, days=DAYS)
    assert not event_content_prunable(NOW - 29 * DAY, (), now=NOW, days=DAYS)


def test_events_without_outcome_are_kept() -> None:
    assert not event_content_prunable(None, (), now=NOW, days=DAYS)


def test_events_still_pending_for_a_work_item_are_kept() -> None:
    old = NOW - 60 * DAY
    assert not event_content_prunable(old, ((3, 2),), now=NOW, days=DAYS)
    assert event_content_prunable(old, ((2, 2), (1, 5)), now=NOW, days=DAYS)


def test_only_content_columns_are_cleared() -> None:
    assert CLEARED_COLUMNS == {
        "trigger_events": ("payload",),
        "run_transcripts": ("messages",),
        "plans": ("content", "conclusion"),
    }
    metadata = {"id", "delivery_id", "state", "plan_hash", "decider", "cost_nanos", "trace_id"}
    assert not metadata & {c for cols in CLEARED_COLUMNS.values() for c in cols}
