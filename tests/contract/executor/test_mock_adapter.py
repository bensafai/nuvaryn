"""`ExecutorAdapter` contract suite, run against the mock adapter [1.1].

The shared tests come from `suite.py`, the fault-point tests below are specific to the mock.
"""

# pyright: reportUnusedImport=false
from __future__ import annotations

import pytest

from contract.executor.suite import (  # noqa: F401
    Case,
    test_adapter_names_its_action_type,
    test_preconditions_are_evaluated,
    test_reconcile_is_scoped_to_the_idempotency_key,
    test_reconcile_tells_applied_from_not_applied,
    test_send_reports_success_with_an_external_ref,
)
from contract.executor.suite import ctx as _ctx
from nuvaryn.adapters.mock.executor import MockExecutor, SimulatedCrash
from nuvaryn.governance.ports import PermanentFailure, Success, Undetermined

PARAMS = {"text": "hello"}


@pytest.fixture
def case() -> Case:
    return Case(MockExecutor("note", effect_class="reconcilable"), PARAMS)


@pytest.fixture
def reconcilable(case: Case) -> Case:
    return case


# Mock-specific: effect counter and fault points.


async def test_the_idempotency_key_reaches_the_external_system() -> None:
    mock = MockExecutor("note", effect_class="idempotent")

    await mock.send(PARAMS, _ctx("a" * 32))
    await mock.send(PARAMS, _ctx("a" * 32, attempt_no=2))

    assert mock.sends == ["a" * 32, "a" * 32]
    assert mock.effects == {"a" * 32: 1}  # idempotent: a repeated key adds no effect


@pytest.mark.parametrize("effect_class", ["reconcilable", "unsafe"])
async def test_non_idempotent_sends_repeat_the_effect(effect_class: str) -> None:
    mock = MockExecutor("note", effect_class=effect_class)  # type: ignore[arg-type]

    await mock.send(PARAMS, _ctx())
    await mock.send(PARAMS, _ctx(attempt_no=2))

    assert mock.effects == {"k" * 32: 2}
    assert mock.duplicates == ["k" * 32]


async def test_failed_precondition_carries_a_reason() -> None:
    mock = MockExecutor("note", precondition_ok=False)

    result = await mock.check_preconditions(PARAMS, _ctx())

    assert (result.ok, result.reason) == (False, "mock precondition failed")


async def test_scripted_results_are_returned_without_an_effect() -> None:
    mock = MockExecutor("note", effect_class="reconcilable")
    mock.send_results.append(PermanentFailure("422"))
    mock.reconcile_results.append(Undetermined("503"))

    assert await mock.send(PARAMS, _ctx()) == PermanentFailure("422")
    assert await mock.reconcile(PARAMS, _ctx()) == Undetermined("503")
    assert mock.effects == {}


@pytest.mark.parametrize(
    ("point", "effect_applied"),
    [("before_attempt_commit", False), ("before_send", False), ("after_send", True)],
)
async def test_fault_points_crash_once_at_their_step(point: str, effect_applied: bool) -> None:
    mock = MockExecutor("note", effect_class="idempotent")
    mock.faults.add(point)  # type: ignore[arg-type]

    async def step_up_to_send() -> None:
        await mock.check_preconditions(PARAMS, _ctx())
        await mock.send(PARAMS, _ctx())

    with pytest.raises(SimulatedCrash):
        await step_up_to_send()

    assert bool(mock.effects) is effect_applied
    assert not mock.faults  # fired once
    assert isinstance(await mock.send(PARAMS, _ctx(attempt_no=2)), Success)


async def test_fault_during_reconcile_crashes_without_answer() -> None:
    mock = MockExecutor("note", effect_class="reconcilable")
    mock.faults.add("during_reconcile")

    with pytest.raises(SimulatedCrash):
        await mock.reconcile(PARAMS, _ctx())

    assert mock.reconciles == ["k" * 32]


def test_simulated_crash_escapes_ordinary_error_handling() -> None:
    assert not issubclass(SimulatedCrash, Exception)
