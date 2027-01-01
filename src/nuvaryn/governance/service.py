"""Approval decisions and operator resolution over the ledger."""

from __future__ import annotations

import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Literal

from nuvaryn import hooks
from nuvaryn.governance.domain.approval import ApprovalSnapshot, effective_state, refusal
from nuvaryn.governance.domain.execution_policy import EffectClass
from nuvaryn.governance.ports import (
    ApprovalConflict,
    ApprovalLedger,
    ApprovalRecord,
    ApprovalView,
    DeciderIdentity,
    ExecutionChange,
    ExecutionView,
    NewExecution,
    Resolution,
)
from nuvaryn.orchestration.ports import ApprovalRow, Clock
from nuvaryn.types import LedgerConflict, Micros


def effective(row: ApprovalRow, now: Micros) -> ApprovalRow:
    """The row as every reader should see it: pending past its expiry is expired, swept or not."""
    if effective_state(_snapshot(row), now) == row.state:
        return row
    return replace(row, state="expired", expired_reason="timeout")


def executed(changes: Iterable[ExecutionChange]) -> list[hooks.ActionExecuted]:
    return [hooks.ActionExecuted(c.id, c.action_type, c.state, c.external_ref) for c in changes]


class LedgerApprovalService:
    """Implements `ApprovalService`. A decision covers the whole plan: no subset."""

    def __init__(
        self,
        ledger: ApprovalLedger,
        clock: Clock,
        effect_classes: Mapping[str, Mapping[str, EffectClass]],
        *,
        max_attempts: int,
    ) -> None:
        self._ledger = ledger
        self._clock = clock
        self._effect_classes = effect_classes  # agent name → action type → effect class
        self._max_attempts = max_attempts

    async def decide(
        self,
        approval_id: int,
        decision: Literal["approve", "reject"],
        plan_hash: str,
        decider: DeciderIdentity,
        reason: str | None,
    ) -> ApprovalView:
        now = self._clock.now()
        state: Literal["approved", "rejected"] = "approved" if decision == "approve" else "rejected"
        try:
            async with self._ledger.transaction() as session:
                row = await session.approval(approval_id)
                executions = self._executions(row) if state == "approved" else ()
                await session.decide_approval(
                    approval_id, state, plan_hash, str(decider), reason, now, executions
                )
        except LedgerConflict:
            async with self._ledger.transaction() as session:
                row = await session.approval(approval_id)
            reason = refusal(_snapshot(row), plan_hash, now) or "already_decided"
            cause = (row.expired_reason or "timeout") if reason == "expired" else None
            raise ApprovalConflict(reason, cause) from None
        await hooks.fire(hooks.ApprovalDecided(approval_id, state, str(decider), plan_hash))
        return ApprovalView(approval_id, state, plan_hash, str(decider), now)

    async def resolve_reconciliation(
        self,
        execution_id: int,
        resolution: Resolution,
        decider: DeciderIdentity,
        reason: str | None,
    ) -> ExecutionView:
        async with self._ledger.transaction() as session:
            view, changes = await session.resolve_execution(
                execution_id, resolution, str(decider), reason, self._clock.now()
            )
        await hooks.fire_all(executed(changes))
        return view

    def _executions(self, row: ApprovalRecord) -> Sequence[NewExecution]:
        """One row per action with a fresh random key: identical plans never share keys."""
        if row.content is None:
            raise LedgerConflict(f"plan {row.plan_id} content was pruned")
        actions: Sequence[Mapping[str, object]] = row.content["actions"]  # pyright: ignore[reportAssignmentType]
        classes = self._effect_classes.get(row.agent_name, {})
        return [
            NewExecution(
                action_index=i,
                action_type=str(action["type"]),
                effect_class=classes.get(str(action["type"]), "unsafe"),
                idempotency_key=secrets.token_hex(16),
                max_attempts=self._max_attempts,
            )
            for i, action in enumerate(actions)
        ]


def _snapshot(row: ApprovalRecord) -> ApprovalSnapshot:
    return ApprovalSnapshot(
        state=row.state,
        expires_at=row.expires_at,
        plan_hash=row.plan_hash,
        decided_plan_hash=row.decided_plan_hash,
        decided_at=row.decided_at,
    )
