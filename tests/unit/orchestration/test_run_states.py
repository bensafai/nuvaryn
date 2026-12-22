"""Run state machine of spec "State Machines" as a Hypothesis state machine."""

from __future__ import annotations

from typing import Literal

import pytest
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule

from nuvaryn.orchestration.domain.run_states import (
    ACTIVE,
    ATTEMPTS_EXHAUSTED,
    TERMINAL,
    IllegalTransition,
    RunSnapshot,
    claim,
    end,
    lose_attempt,
    new_run,
    refuse,
    usage_limit_reason,
)

type EndState = Literal["proposed", "completed_noop", "failed", "failed_limit"]
END_STATES: tuple[EndState, ...] = ("proposed", "completed_noop", "failed", "failed_limit")


class RunMachine(RuleBasedStateMachine):
    run: RunSnapshot

    @initialize(max_attempts=st.integers(min_value=1, max_value=4))
    def create(self, max_attempts: int) -> None:
        self.run = new_run(max_attempts=max_attempts)
        assert self.run.state == "queued"

    @rule(reserved=st.booleans())
    def claim(self, reserved: bool) -> None:
        before = self.run
        if before.state not in ("queued", "budget_blocked"):
            with pytest.raises(IllegalTransition):
                claim(before, reserved=reserved)
            return
        self.run = claim(before, reserved=reserved)
        if reserved:
            assert self.run.state == "running"
            assert self.run.attempt_count == before.attempt_count + 1
            assert self.run.fencing_token == before.fencing_token + 1
        elif before.state == "budget_blocked":
            assert self.run == before  # a refused retry writes nothing
        else:
            assert self.run.state == "budget_blocked"
            assert self.run.attempt_count == before.attempt_count

    @rule(to=st.sampled_from(END_STATES))
    def end(self, to: EndState) -> None:
        before = self.run
        reason = None if to in ("proposed", "completed_noop") else usage_limit_reason("requests")
        if before.state != "running":
            with pytest.raises(IllegalTransition):
                end(before, to, reason)
            return
        self.run = end(before, to, reason)
        assert self.run.state == to

    @rule()
    def lose(self) -> None:
        before = self.run
        if before.state != "running":
            with pytest.raises(IllegalTransition):
                lose_attempt(before)
            return
        self.run = lose_attempt(before)
        if before.attempt_count < before.max_attempts:
            assert self.run.state == "queued"
        else:
            assert (self.run.state, self.run.failure_reason) == ("failed", ATTEMPTS_EXHAUSTED)

    @invariant()
    def attempts_bounded(self) -> None:
        assert 0 <= self.run.attempt_count <= self.run.max_attempts
        assert self.run.fencing_token == self.run.attempt_count

    @invariant()
    def failure_reason_iff_failed(self) -> None:
        failed = self.run.state in ("failed", "failed_limit")
        assert (self.run.failure_reason is not None) is failed

    @invariant()
    def state_partition(self) -> None:
        assert (self.run.state in ACTIVE) is not (self.run.state in TERMINAL)


TestRunMachine = RunMachine.TestCase


def test_a_failed_end_requires_a_reason() -> None:
    running = claim(new_run(max_attempts=3), reserved=True)
    with pytest.raises(IllegalTransition, match="reason"):
        end(running, "failed", None)


def test_a_successful_end_carries_no_reason() -> None:
    running = claim(new_run(max_attempts=3), reserved=True)
    with pytest.raises(IllegalTransition, match="reason"):
        end(running, "proposed", "output_validation")


def test_usage_limit_reason_names_the_limit() -> None:
    assert usage_limit_reason("total_tokens") == "usage_limit:total_tokens"


def test_new_run_requires_at_least_one_attempt() -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        new_run(max_attempts=0)


def test_refusing_ends_a_waiting_run_and_nothing_else() -> None:
    queued = new_run(max_attempts=3)
    for run in (queued, claim(queued, reserved=False)):
        refused = refuse(run)
        assert (refused.state, refused.failure_reason) == (
            "failed_limit",
            "worst_case_exceeds_daily_cap",
        )
    with pytest.raises(IllegalTransition):
        refuse(claim(queued, reserved=True))
