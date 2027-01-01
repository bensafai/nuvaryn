"""1,000 fault-injected executions over the four injection points, zero duplicate effects
for `idempotent` and `reconcilable` action types on the mock adapter.

Every execution gets one fault the first time the executor sees it, cycling through the points, so
every combination of effect class and fault is equally often.
`during_reconcile` comes with `after_send`, so the attempt is ambiguous and reconciliation runs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from integration.conftest import project  # noqa: F401  # pyright: ignore[reportUnusedImport]
from integration.test_executor_protocol import (
    _approve,  # pyright: ignore[reportPrivateUsage]
    _loop,  # pyright: ignore[reportPrivateUsage]
    _rows,  # pyright: ignore[reportPrivateUsage]
    _settings,  # pyright: ignore[reportPrivateUsage]
    ledger,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from integration.test_run_limits import T0
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import FaultPoint, MockExecutor, SimulatedCrash
from nuvaryn.governance.domain.execution_policy import EffectClass
from nuvaryn.governance.executor_loop import ExecutorLoop
from nuvaryn.governance.ports import (
    ExecutionContext,
    PreconditionResult,
    ReconcileResult,
    SendResult,
)
from nuvaryn.testing.clock import ControllableClock

pytestmark = pytest.mark.duplicate_effects

EXECUTIONS = 500  # per effect class
PLAN = 20  # actions per plan
FAULTS: list[set[FaultPoint]] = [
    {"before_attempt_commit"},
    {"before_send"},
    {"after_send"},
    {"after_send", "during_reconcile"},
]


class Injecting(MockExecutor):
    """Arms one fault set per execution, on its first precondition check."""

    def __init__(
        self,
        action_type: str,
        counter: list[int],
        faults: list[set[FaultPoint]] = FAULTS,
        **kwargs: Any,
    ) -> None:
        super().__init__(action_type, **kwargs)
        self.counter = counter
        self.cycle = faults
        self.armed: dict[str, set[FaultPoint]] = {}  # by execution: they interleave

    async def check_preconditions(self, params: Any, ctx: ExecutionContext) -> PreconditionResult:
        if ctx.idempotency_key not in self.armed:
            self.armed[ctx.idempotency_key] = set(self.cycle[self.counter[0] % len(self.cycle)])
            self.counter[0] += 1
        self.faults = self.armed[ctx.idempotency_key]
        return await super().check_preconditions(params, ctx)

    async def send(self, params: Any, ctx: ExecutionContext) -> SendResult:
        self.faults = self.armed[ctx.idempotency_key]
        return await super().send(params, ctx)

    async def reconcile(self, params: Any, ctx: ExecutionContext) -> ReconcileResult:
        self.faults = self.armed[ctx.idempotency_key]
        return await super().reconcile(params, ctx)


async def _drain(loops: list[ExecutorLoop], clock: ControllableClock) -> int:
    """Run the loops side by side until two idle rounds. Crashes are counted and survived."""
    crashes = idle = 0
    while idle < 2:
        results = await asyncio.gather(*(loop.run_once() for loop in loops), return_exceptions=True)
        for result in results:
            if isinstance(result, SimulatedCrash):
                crashes += 1
            elif isinstance(result, BaseException):
                raise result
        if all(r is None for r in results):
            idle += 1
            await clock.advance(600)  # past lease expiry and every backoff
        else:
            idle = 0
    return crashes


@pytest.mark.parametrize(
    ("point", "state", "sends"),
    [
        ("before_attempt_commit", "succeeded", 100),  # nothing can have been sent, so it runs
        ("before_send", "reconciliation_required", 0),  # nobody knows, so an operator decides
        ("after_send", "reconciliation_required", 100),
    ],
)
async def test_unsafe_executions_are_never_resent_after_a_crash_that_may_have_sent(
    ledger: SqlLedger,  # noqa: F811
    project: Path,  # noqa: F811
    point: FaultPoint,
    state: str,
    sends: int,
) -> None:
    """Racing decisions, a crash, then two workers racing for the expired leases."""
    clock = ControllableClock(T0)
    unsafe = Injecting("unsafe", [0], [{point}], effect_class="unsafe")
    for n in range(100):  # one plan each: actions after a reconciliation_required one stay pending
        await _approve(ledger, clock, [unsafe], key=f"plan-{n}", deciders=2)

    crashes = await _drain(_two_workers(ledger, clock, project, [unsafe]), clock)

    executions = await _rows(ledger, s.executions)
    assert crashes == 100
    assert [x["state"] for x in executions] == [state] * 100
    assert len(unsafe.sends) == sends
    assert unsafe.duplicates == []


def _two_workers(
    ledger: SqlLedger,  # noqa: F811
    clock: ControllableClock,
    project: Path,  # noqa: F811
    executors: Sequence[MockExecutor],
) -> list[ExecutorLoop]:
    known = {"limited": {e.action_type: e for e in executors}}
    return [
        ExecutorLoop(ledger, clock, known, worker_id=f"x-{n}", settings=_settings(project))
        for n in (1, 2)
    ]


@pytest.mark.parametrize("effect", ["idempotent", "reconcilable"])
async def test_racing_decisions_and_workers_on_reclaimed_executions_send_once(
    ledger: SqlLedger,  # noqa: F811
    project: Path,  # noqa: F811
    effect: EffectClass,
) -> None:
    """Racing approval decisions, then two workers claiming the same expired leases
    concurrently: one execution per action and one effect each."""
    clock = ControllableClock(T0)
    executor = Injecting("act", [0], effect_class=effect)
    for n in range(100):
        await _approve(ledger, clock, [executor], key=f"plan-{n}", deciders=2)

    crashes = await _drain(_two_workers(ledger, clock, project, [executor]), clock)

    executions = await _rows(ledger, s.executions)
    assert crashes == (125 if effect == "reconcilable" else 100)
    assert [x["state"] for x in executions] == ["succeeded"] * 100
    assert executor.duplicates == []
    assert len(executor.effects) == 100


@pytest.mark.parametrize("effect", ["idempotent", "reconcilable"])
async def test_no_duplicate_effects_under_injected_crashes(
    ledger: SqlLedger,  # noqa: F811
    project: Path,  # noqa: F811
    effect: EffectClass,
) -> None:
    clock = ControllableClock(T0)
    executor = Injecting("act", [0], effect_class=effect)
    for n in range(EXECUTIONS // PLAN):
        await _approve(ledger, clock, [executor] * PLAN, key=f"plan-{n}")

    crashes = await _drain([_loop(ledger, clock, project, [executor])], clock)

    executions = await _rows(ledger, s.executions)
    assert [x["state"] for x in executions] == ["succeeded"] * EXECUTIONS
    assert executor.counter[0] == EXECUTIONS
    assert EXECUTIONS // len(FAULTS) >= 100  # of each fault, they cycle
    # every execution crashed once, and a reconcilable one also during its reconciliation
    twice = EXECUTIONS // len(FAULTS) if effect == "reconcilable" else 0
    assert crashes == EXECUTIONS + twice
    assert executor.duplicates == []
    assert len(executor.effects) == EXECUTIONS
