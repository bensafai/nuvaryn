"""Mock `ExecutorAdapter` with fault points and an effect counter.

`effects` counts logical effects per idempotency key in the simulated external system:
an `idempotent` action deduplicates on the key, `reconcilable` and `unsafe` repeat the effect.
A fault point raises `SimulatedCrash` once, which models process death at that step.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from nuvaryn.governance.domain.execution_policy import EffectClass
from nuvaryn.governance.ports import (
    Applied,
    ExecutionContext,
    NotApplied,
    PreconditionResult,
    ReconcileResult,
    SendResult,
    Success,
)

type FaultPoint = Literal["before_attempt_commit", "before_send", "after_send", "during_reconcile"]


class SimulatedCrash(BaseException):
    """Process death at a fault point. A BaseException, so `except Exception` cannot absorb it."""


class MockExecutor:
    def __init__(
        self,
        action_type: str = "note",
        *,
        effect_class: EffectClass = "idempotent",
        precondition_ok: bool = True,
    ) -> None:
        self.action_type = action_type
        self.effect_class: EffectClass = effect_class
        self.precondition_ok = precondition_ok
        self.faults: set[FaultPoint] = set()
        self.send_results: list[SendResult] = []  # scripted answers, consumed before success
        self.reconcile_results: list[ReconcileResult] = []
        self.effects: dict[str, int] = {}
        self.sends: list[str] = []
        self.reconciles: list[str] = []

    def _fire(self, point: FaultPoint) -> None:
        if point in self.faults:
            self.faults.discard(point)
            raise SimulatedCrash(point)

    @property
    def duplicates(self) -> list[str]:
        return sorted(key for key, n in self.effects.items() if n > 1)

    async def check_preconditions(
        self, params: Mapping[str, object], ctx: ExecutionContext
    ) -> PreconditionResult:
        # Preconditions run right before the attempt commit, so this is that fault point.
        self._fire("before_attempt_commit")
        if self.precondition_ok:
            return PreconditionResult(ok=True)
        return PreconditionResult(ok=False, reason="mock precondition failed")

    async def send(self, params: Mapping[str, object], ctx: ExecutionContext) -> SendResult:
        self._fire("before_send")
        key = ctx.idempotency_key
        self.sends.append(key)
        if self.send_results:
            return self.send_results.pop(0)
        if self.effect_class == "idempotent":
            self.effects[key] = 1
        else:
            self.effects[key] = self.effects.get(key, 0) + 1
        self._fire("after_send")
        return Success(external_ref=f"mock:{key}")

    async def reconcile(
        self, params: Mapping[str, object], ctx: ExecutionContext
    ) -> ReconcileResult:
        key = ctx.idempotency_key
        self.reconciles.append(key)
        self._fire("during_reconcile")
        if self.reconcile_results:
            return self.reconcile_results.pop(0)
        return Applied(f"mock:{key}") if key in self.effects else NotApplied()
