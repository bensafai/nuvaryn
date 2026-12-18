"""Prune eligibility of ledger content.

Pure rules. The ledger adapter runs the same conditions as conditional `UPDATE … SET <content> =
NULL` statements, so a second prune is a no-op.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from nuvaryn.orchestration.domain.run_states import TERMINAL
from nuvaryn.types import Micros

DAY_US = 86_400_000_000

# Content only. Identifiers, states, timestamps, costs, hashes, deciders and receipts stay.
CLEARED_COLUMNS: Mapping[str, tuple[str, ...]] = {
    "trigger_events": ("payload",),
    "run_transcripts": ("messages",),
    "plans": ("content", "conclusion"),
}

# The executor still reads the plan parameters while an execution is in one of these.
PLAN_HOLDING_EXECUTIONS = frozenset({"pending", "in_progress", "reconciliation_required"})


def cutoff(now: Micros, days: int) -> Micros:
    return now - days * DAY_US


def run_content_prunable(state: str, ended_at: Micros | None, *, now: Micros, days: int) -> bool:
    return state in TERMINAL and ended_at is not None and ended_at <= cutoff(now, days)


def plan_content_prunable(
    run_prunable: bool, approval_state: str | None, execution_states: Iterable[str]
) -> bool:
    if not run_prunable or approval_state == "pending":
        return False
    return not PLAN_HOLDING_EXECUTIONS.intersection(execution_states)


def event_content_prunable(
    outcome_at: Micros | None,
    held_versions: Iterable[tuple[int, int]],
    *,
    now: Micros,
    days: int,
) -> bool:
    """`held_versions`: (item_version, processed_version) of its coalesced or capped rows."""
    if outcome_at is None or outcome_at > cutoff(now, days):
        return False
    return all(item <= processed for item, processed in held_versions)
