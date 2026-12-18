"""1,000 fault-injected executions over the four injection points, zero duplicate effects
for `idempotent` and `reconcilable` action types on the mock adapter.

Every execution gets one fault the first time the executor sees it, cycling through the points.
`during_reconcile` comes with `after_send`, so the attempt is ambiguous and reconciliation runs.
"""

from __future__ import annotations

import asyncio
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
from nuvaryn.governance.executor_loop import ExecutorLoop
from nuvaryn.governance.ports import ExecutionContext, PreconditionResult
from nuvaryn.testing.clock import ControllableClock

pytestmark = pytest.mark.duplicate_effects

EXECUTIONS = 1_000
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
        self.seen: set[str] = set()

    async def check_preconditions(self, params: Any, ctx: ExecutionContext) -> PreconditionResult:
        if ctx.idempotency_key not in self.seen:
            self.seen.add(ctx.idempotency_key)
            self.faults = set(self.cycle[self.counter[0] % len(self.cycle)])
            self.counter[0] += 1
        return await super().check_preconditions(params, ctx)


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


async def test_unsafe_executions_crashing_after_the_response_are_never_resent(
    ledger: SqlLedger,  # noqa: F811
    project: Path,  # noqa: F811
) -> None:
    """A crash between the response and the receipt commit, then a lease-expiry reclaim: an
    `unsafe` action ends in `reconciliation_required` and is sent exactly once."""
    clock = ControllableClock(T0)
    counter = [0]
    unsafe = Injecting("unsafe", counter, [{"after_send"}], effect_class="unsafe")
    for n in range(50):  # one plan each: actions after a reconciliation_required one stay pending
        await _approve(ledger, clock, [unsafe], key=f"plan-{n}")

    crashes = await _drain([_loop(ledger, clock, project, [unsafe])], clock)

    executions = await _rows(ledger, s.executions)
    assert crashes == 50
    assert {x["state"] for x in executions} == {"reconciliation_required"}
    assert len(unsafe.sends) == 50
    assert unsafe.duplicates == []


async def test_racing_decisions_and_workers_on_reclaimed_executions_send_once(
    ledger: SqlLedger,  # noqa: F811
    project: Path,  # noqa: F811
) -> None:
    """Racing approval decisions, then two workers claiming the same expired leases
    concurrently: one execution per action and one effect each."""
    clock = ControllableClock(T0)
    counter = [0]
    idem = Injecting("idem", counter, effect_class="idempotent")
    recon = Injecting("recon", counter, effect_class="reconcilable")
    await _approve(ledger, clock, [idem, recon] * 50, deciders=4)
    executors = {"limited": {e.action_type: e for e in (idem, recon)}}
    loops = [
        ExecutorLoop(ledger, clock, executors, worker_id=f"x-{n}", settings=_settings(project))
        for n in (1, 2)
    ]

    await _drain(loops, clock)

    executions = await _rows(ledger, s.executions)
    assert len(executions) == 100
    assert {x["state"] for x in executions} == {"succeeded"}
    assert idem.duplicates == []
    assert recon.duplicates == []
    assert len(idem.effects) + len(recon.effects) == 100


async def test_no_duplicate_effects_under_injected_crashes(
    ledger: SqlLedger,  # noqa: F811
    project: Path,  # noqa: F811
) -> None:
    clock = ControllableClock(T0)
    counter = [0]
    idem = Injecting("idem", counter, effect_class="idempotent")
    recon = Injecting("recon", counter, effect_class="reconcilable")
    await _approve(ledger, clock, [idem, recon] * (EXECUTIONS // 2))
    loop = _loop(ledger, clock, project, [idem, recon])

    crashes = idle = 0
    while idle < 2:
        try:
            did = await loop.run_once()
        except SimulatedCrash:
            crashes += 1
            did = 1
        if did is None:
            idle += 1
            await clock.advance(600)  # past lease expiry and every backoff
        else:
            idle = 0

    executions = await _rows(ledger, s.executions)
    assert len(executions) == EXECUTIONS
    assert counter[0] == EXECUTIONS
    assert crashes >= EXECUTIONS  # every execution crashed at least once
    assert {x["state"] for x in executions} == {"succeeded"}
    assert idem.duplicates == []
    assert recon.duplicates == []
    assert len(idem.effects) + len(recon.effects) == EXECUTIONS
