"""Work item rules as a Hypothesis state machine.

The machine plays the ledger: it keeps one work item and its active run, and asks the domain
rules for every decision the dispatcher, run claim, run end, and catch-up job would take.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from nuvaryn.orchestration.domain.work_item import (
    WorkItemRules,
    WorkItemState,
    admit,
    is_capped,
    needs_run,
)

DAY = 86_400_000_000
COOLDOWN = 300_000_000
CAP = 3


def _day(now: int) -> str:
    return str(now // DAY)


@dataclass(frozen=True)
class _Queued:
    not_before: int


@dataclass(frozen=True)
class _Running:
    input_version: int
    started_at: int


class WorkItemMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.policy = WorkItemRules(cooldown_us=COOLDOWN, daily_cap=CAP)
        self.now = 1_000 * DAY
        self.item = WorkItemState()
        self.active: _Queued | _Running | None = None
        self.previous_start: int | None = None
        self.created_per_day: dict[str, int] = {}

    def _create_run(self) -> bool:
        admission = admit(self.item, _day(self.now), self.now, self.policy)
        if admission is None:
            return False
        self.item = admission.item
        self.active = _Queued(admission.not_before)
        day = _day(self.now)
        self.created_per_day[day] = self.created_per_day.get(day, 0) + 1
        return True

    @rule(dt=st.integers(0, 2 * COOLDOWN))
    def event(self, dt: int) -> None:
        self.now += dt
        self.item = replace(self.item, pending_version=self.item.pending_version + 1)
        before = self.active
        if self.active is None:
            capped = is_capped(self.item, _day(self.now), self.policy)
            assert self._create_run() is not capped
        else:
            # Later events never postpone a queued run.
            assert self.active == before

    @rule(dt=st.integers(0, COOLDOWN))
    def claim(self, dt: int) -> None:
        self.now += dt
        if not isinstance(self.active, _Queued) or self.now < self.active.not_before:
            return
        if self.previous_start is not None:
            assert self.now >= self.previous_start + COOLDOWN
        # The input is frozen at start: events that arrive later wait for a follow-up.
        self.active = _Running(self.item.pending_version, self.now)
        self.item = replace(self.item, last_run_started_at=self.now)
        self.previous_start = self.now

    @precondition(lambda self: isinstance(self.active, _Running))  # pyright: ignore[reportUnknownLambdaType, reportUnknownMemberType]
    @rule(dt=st.integers(0, COOLDOWN))
    def end(self, dt: int) -> None:
        assert isinstance(self.active, _Running)
        self.now += dt
        self.item = replace(self.item, processed_version=self.active.input_version)
        self.active = None
        if needs_run(self.item):
            capped = is_capped(self.item, _day(self.now), self.policy)
            # Exactly one follow-up when newer events are pending and the cap allows it.
            assert self._create_run() is not capped
            if not capped:
                assert isinstance(self.active, _Queued)
                assert self.previous_start is not None
                assert self.active.not_before == max(self.now, self.previous_start + COOLDOWN)

    @rule(days=st.integers(0, 2), dt=st.integers(0, DAY))
    def advance(self, days: int, dt: int) -> None:
        self.now += days * DAY + dt

    @rule()
    def catch_up(self) -> None:
        if self.active is not None or not needs_run(self.item):
            return
        fresh_day = self.item.runs_day != _day(self.now)
        created = self._create_run()
        if fresh_day:
            assert created, "a new budget day always gets the catch-up run"

    @invariant()
    def versions_are_ordered(self) -> None:
        assert 0 <= self.item.processed_version <= self.item.pending_version

    @invariant()
    def running_input_is_within_pending(self) -> None:
        if isinstance(self.active, _Running):
            assert self.item.processed_version <= self.active.input_version
            assert self.active.input_version <= self.item.pending_version

    @invariant()
    def cap_holds_per_budget_day(self) -> None:
        assert all(n <= CAP for n in self.created_per_day.values())
        if self.item.runs_day is not None:
            assert self.item.runs_today == self.created_per_day[self.item.runs_day]

    @invariant()
    def queued_run_respects_the_cooldown(self) -> None:
        if isinstance(self.active, _Queued) and self.previous_start is not None:
            assert self.active.not_before >= self.previous_start + COOLDOWN


WorkItemMachine.TestCase.settings = settings(max_examples=200, stateful_step_count=40)
TestWorkItem = WorkItemMachine.TestCase


def test_disabled_cooldown_and_cap() -> None:
    rules = WorkItemRules(cooldown_us=0, daily_cap=None)
    item = WorkItemState(pending_version=1, last_run_started_at=50, runs_day="1", runs_today=99)
    admission = admit(item, "1", 60, rules)
    assert admission is not None
    assert admission.not_before == 60
    assert admission.item.runs_today == 100


def test_first_run_of_a_new_day_resets_the_count() -> None:
    rules = WorkItemRules(cooldown_us=COOLDOWN, daily_cap=CAP)
    item = WorkItemState(pending_version=4, processed_version=1, runs_day="1", runs_today=CAP)
    assert is_capped(item, "1", rules)
    admission = admit(item, "2", 0, rules)
    assert admission is not None
    assert (admission.item.runs_day, admission.item.runs_today) == ("2", 1)
