"""Manual-only dispatch decisions."""

from __future__ import annotations

import pytest

from nuvaryn.ingestion.domain.dispatch import agent_decision, event_outcome, unbound_reason


@pytest.mark.parametrize(
    ("target", "reason"),
    [(None, "no target agent"), ("ghost", "'ghost' is not enabled")],
)
def test_unbound_events_get_a_reason(target: str | None, reason: str) -> None:
    assert reason in (unbound_reason(target, {"triage", "nightly"}) or "")


def test_every_enabled_agent_is_manually_dispatchable() -> None:
    # a schedule-only agent binds a manual event too
    assert unbound_reason("nightly", {"triage", "nightly"}) is None


@pytest.mark.parametrize(
    ("active_state", "outcome", "joins_run"),
    [
        (None, "dispatched", False),
        ("queued", "coalesced", True),
        ("budget_blocked", "coalesced", True),
        ("running", "coalesced", False),
    ],
)
def test_agent_decision_follows_the_active_run(
    active_state: str | None, outcome: str, joins_run: bool
) -> None:
    decision = agent_decision(active_state)
    assert (decision.outcome, decision.joins_run) == (outcome, joins_run)
    assert decision.reason


def test_running_run_leaves_the_event_pending_for_follow_up() -> None:
    assert agent_decision("running").reason == "pending for follow-up"


@pytest.mark.parametrize(
    ("outcomes", "state"),
    [
        ({"a": "coalesced", "b": "dispatched"}, "dispatched"),
        ({"a": "capped", "b": "coalesced"}, "coalesced"),
        ({"a": "skipped_guard", "b": "capped"}, "capped"),
        ({"a": "skipped_guard"}, "skipped_guard"),
    ],
)
def test_event_outcome_takes_the_strongest_agent_outcome(
    outcomes: dict[str, str], state: str
) -> None:
    derived, reason = event_outcome(outcomes)  # type: ignore[arg-type]
    assert derived == state
    assert reason == ", ".join(f"{a}={o}" for a, o in sorted(outcomes.items()))
