"""Full dispatch outcome decision with reasons."""

from __future__ import annotations

import pytest

from nuvaryn.ingestion.domain.dispatch import (
    agent_decision,
    evaluate_guard,
    event_outcome,
    self_authored_reason,
    unbound_reason,
)
from nuvaryn.ingestion.domain.events import GuardEvent

EVENT = GuardEvent(
    source="github",
    source_instance="github.com",
    event_type="issues.opened",
    actor="octocat",
    event_time=0,
    payload={"issue": {"labels": ["bug"]}},
)


def test_dispatched_when_no_run_is_active() -> None:
    decision = agent_decision(None)
    assert (decision.outcome, decision.joins_run, decision.reason) == (
        "dispatched",
        False,
        "new run queued",
    )


@pytest.mark.parametrize("state", ["queued", "budget_blocked"])
def test_coalesced_into_a_run_whose_input_is_not_frozen(state: str) -> None:
    decision = agent_decision(state)
    assert (decision.outcome, decision.joins_run) == ("coalesced", True)
    assert state in decision.reason


def test_coalesced_for_follow_up_while_running() -> None:
    decision = agent_decision("running")
    assert (decision.outcome, decision.joins_run) == ("coalesced", False)
    assert decision.reason == "pending for follow-up"


def test_coalescing_disabled_never_joins_a_queued_run() -> None:
    decision = agent_decision("queued", coalescing=False)
    assert (decision.outcome, decision.joins_run) == ("coalesced", False)
    assert "coalescing disabled" in decision.reason


def test_capped_when_no_run_is_active_and_the_cap_is_reached() -> None:
    decision = agent_decision(None, capped=True)
    assert (decision.outcome, decision.joins_run) == ("capped", False)
    assert "daily run cap" in decision.reason


def test_an_active_run_wins_over_the_cap() -> None:
    # Step 4 before step 5: joining an active run needs no new run, so the cap does not apply.
    assert agent_decision("queued", capped=True).outcome == "coalesced"


def test_guard_false_is_skipped_guard() -> None:
    def reject(event: GuardEvent) -> bool:
        return "wontfix" in str(event.payload)

    decision = evaluate_guard(reject, EVENT)
    assert decision is not None
    assert (decision.outcome, decision.reason) == ("skipped_guard", "guard returned false")


def test_guard_error_is_skipped_guard_with_guard_error() -> None:
    def broken(event: GuardEvent) -> bool:
        raise RuntimeError(event.event_type)

    decision = evaluate_guard(broken, EVENT)
    assert decision is not None
    assert (decision.outcome, decision.reason) == ("skipped_guard", "guard_error")


def test_an_async_guard_never_passes_an_event() -> None:
    async def reject(event: GuardEvent) -> bool:
        return False

    decision = evaluate_guard(reject, EVENT)  # type: ignore[arg-type]
    assert decision is not None
    assert (decision.outcome, decision.reason) == ("skipped_guard", "guard_error")


def test_a_guard_result_without_a_truth_value_is_a_guard_error() -> None:
    class Ambiguous:
        def __bool__(self) -> bool:
            raise ValueError("no single truth value")

    decision = evaluate_guard(lambda event: Ambiguous(), EVENT)  # type: ignore[arg-type,return-value]
    assert decision is not None
    assert decision.reason == "guard_error"


def test_passing_or_absent_guard_decides_nothing() -> None:
    def accept(event: GuardEvent) -> bool:
        return event.actor == "octocat"

    assert evaluate_guard(accept, EVENT) is None
    assert evaluate_guard(None, EVENT) is None


def test_guard_event_payload_is_read_only() -> None:
    with pytest.raises(TypeError):
        EVENT.payload["issue"] = {}  # type: ignore[index]


def test_self_authored_event_is_dropped_with_reason() -> None:
    reason = self_authored_reason("acme-bot[bot]", ["acme-bot[bot]"], enabled=True)
    assert reason is not None
    assert "acme-bot[bot]" in reason


@pytest.mark.parametrize(
    ("actor", "bots", "enabled"),
    [
        ("octocat", ["acme-bot[bot]"], True),
        (None, ["acme-bot[bot]"], True),
        ("acme-bot[bot]", ["acme-bot[bot]"], False),
    ],
)
def test_other_actors_and_disabled_drop_keep_the_event(
    actor: str | None, bots: list[str], enabled: bool
) -> None:
    assert self_authored_reason(actor, bots, enabled=enabled) is None


def test_dropped_unbound_has_a_reason() -> None:
    assert unbound_reason("ghost", {"triage"}) == "agent 'ghost' is not enabled"


@pytest.mark.parametrize(
    ("outcomes", "state", "reason"),
    [
        ({"a": "dispatched", "b": "skipped_guard"}, "dispatched", "a=dispatched, b=skipped_guard"),
        ({"a": "capped", "b": "coalesced"}, "coalesced", "a=capped, b=coalesced"),
        ({"a": "skipped_guard", "b": "capped"}, "capped", "a=skipped_guard, b=capped"),
        ({"a": "skipped_guard"}, "skipped_guard", "a=skipped_guard"),
    ],
)
def test_event_outcome_and_reason_from_agent_rows(
    outcomes: dict[str, str], state: str, reason: str
) -> None:
    assert event_outcome(outcomes) == (state, reason)  # pyright: ignore[reportArgumentType]


def test_a_bot_login_matches_in_any_case() -> None:
    assert self_authored_reason("Nuvaryn-Bot", ["nuvaryn-bot"], enabled=True) is not None
    assert self_authored_reason("octocat", ["nuvaryn-bot"], enabled=True) is None
