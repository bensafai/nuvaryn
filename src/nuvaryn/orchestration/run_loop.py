"""Run loop of one worker: recover, claim, run with heartbeat, end.

Every transition is a ledger write in its own short transaction, never held across a model call.
A lost claim (heartbeat or run end hits StaleFencingToken) stops the attempt without a run end:
recovery requeues or fails the run and settles the attempt once the lease has expired.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Sequence
from contextlib import nullcontext

import anyio
from anyio import CancelScope

from nuvaryn import hooks
from nuvaryn.orchestration.domain.budget import budget_day
from nuvaryn.orchestration.ports import (
    AttemptOutcome,
    AttemptRunner,
    Claimed,
    Clock,
    LostRun,
    RunEndEffects,
    RunLedger,
    RunResult,
)
from nuvaryn.routing.ports import TelemetryExporter
from nuvaryn.runtime.logging import bind_run
from nuvaryn.runtime.outcome import write_outcome
from nuvaryn.settings import Settings
from nuvaryn.types import FencedRef, StaleFencingToken, usd_to_nanos

RECOVERY_BATCH = 10
_US = 1_000_000
_log = logging.getLogger("nuvaryn.orchestration.run_loop")


_NO_CAP = 2**63 - 1  # largest BIGINT: no reservation reaches it


class RunLoop:
    def __init__(
        self,
        ledger: RunLedger,
        clock: Clock,
        runner: AttemptRunner,
        *,
        worker_id: str,
        settings: Settings,
        telemetry: TelemetryExporter | None = None,
    ) -> None:
        self._ledger = ledger
        self._telemetry = telemetry
        self._clock = clock
        self._runner = runner
        self._worker = worker_id
        # breaker off: reservations still count spend, the cap just never refuses one
        self._cap = (
            usd_to_nanos(settings.budget.daily_cap_usd)
            if settings.budget.breaker_enabled
            else _NO_CAP
        )
        self._timezone = settings.budget.timezone
        self._lease = settings.worker.lease_s * _US
        self._heartbeat = settings.worker.heartbeat_s * _US
        self._approval_expiry = settings.approvals.expiry_h * 3600 * _US

    async def run_once(self) -> int | None:
        """Recover expired attempts, then claim and run at most one run. Its id, or None."""
        now = self._clock.now()
        async with self._ledger.transaction() as session:
            lost = await session.recover_expired_runs(now, RECOVERY_BATCH)
        await hooks.fire_all(_failed_events(lost))  # after commit
        async with self._ledger.transaction() as session:
            claimed = await session.claim_next_run(
                self._worker, now, now + self._lease, budget_day(now, self._timezone), self._cap
            )
        if isinstance(claimed, LostRun):
            await hooks.fire_all(_failed_events([claimed], "failed_limit"))
            return claimed.run_id
        if not isinstance(claimed, Claimed):
            return None
        ref = FencedRef(claimed.run.id, claimed.fencing_token)
        attributes: dict[str, str | int | float] = {
            "nuvaryn.run_id": claimed.run.id,
            "nuvaryn.trace_id": claimed.run.trace_id,
            "nuvaryn.agent": claimed.run.agent_name,
            "nuvaryn.attempt": claimed.attempt_no,
        }
        span = self._telemetry.span("nuvaryn.run", attributes) if self._telemetry else nullcontext()
        # every entry from claim to run end carries run and trace id
        with bind_run(run_id=claimed.run.id, trace_id=claimed.run.trace_id):
            try:
                with span:
                    outcome = await self._attempt(claimed, ref)
            except anyio.get_cancelled_exc_class():
                await self._release(ref)
                raise
            if outcome is not None:
                result = outcome.result
                if result.state == "proposed":
                    expires_at = self._clock.now() + self._approval_expiry
                    result = dataclasses.replace(result, approval_expires_at=expires_at)
                try:
                    effects = await write_outcome(
                        lambda: self._write_end(ref, outcome.messages_json, result)
                    )
                except StaleFencingToken:
                    pass  # lost after the agent step: recovery settles it
                else:
                    _log_effects(result.plan.plan_hash if result.plan else None, effects)
                    await hooks.fire_all(_hook_events(claimed.run.id, result, effects))
        return claimed.run.id

    async def _write_end(
        self, ref: FencedRef, messages_json: bytes, result: RunResult
    ) -> RunEndEffects:
        async with self._ledger.transaction() as session:
            await session.save_transcript(ref, messages_json)
            return await session.write_run_result(ref, result)

    async def _attempt(self, claimed: Claimed, ref: FencedRef) -> AttemptOutcome | None:
        outcome: AttemptOutcome | None = None
        async with anyio.create_task_group() as tg:
            tg.start_soon(self._renew, ref, tg.cancel_scope)
            try:
                outcome = await self._runner.run(claimed)
            except StaleFencingToken:
                outcome = None
            tg.cancel_scope.cancel()
        return outcome

    async def _release(self, ref: FencedRef) -> None:
        """Worker shutdown: hand the run back now instead of waiting for lease expiry."""
        with CancelScope(shield=True):
            try:
                async with self._ledger.transaction() as session:
                    lost = await session.release_run(ref, "worker_shutdown")
            except StaleFencingToken:
                return  # already lost: recovery settles it
            await hooks.fire_all(_failed_events([lost]))

    async def _renew(self, ref: FencedRef, scope: CancelScope) -> None:
        """Heartbeat lease renewal. A lost claim cancels the running attempt. A failing ledger is
        retried until the lease has expired, so a short outage does not cost the attempt."""
        expires_at = self._clock.now() + self._lease
        while True:
            await self._clock.sleep_until(self._clock.now() + self._heartbeat)
            until = self._clock.now() + self._lease
            try:
                async with self._ledger.transaction() as session:
                    await session.heartbeat_run(ref, until)
                expires_at = until
            except StaleFencingToken:
                scope.cancel()
                return
            except Exception:
                _log.warning("run %s: heartbeat failed", ref.id, exc_info=True)
                if self._clock.now() >= expires_at:
                    scope.cancel()
                    return


def _failed_events(lost: Sequence[LostRun], state: str = "failed") -> list[hooks.HookEvent]:
    return [hooks.RunFailed(x.run_id, state, x.failure_reason) for x in lost if x.failure_reason]


def _hook_events(run_id: int, result: RunResult, effects: RunEndEffects) -> list[hooks.HookEvent]:
    if result.state in ("failed", "failed_limit"):
        return [hooks.RunFailed(run_id, result.state, result.failure_reason)]
    if effects.approval_id is None or result.plan is None:
        return []
    actions: list[dict[str, object]] = result.plan.content.get("actions", [])  # pyright: ignore[reportAssignmentType]
    return [
        hooks.PlanProposed(
            run_id,
            effects.approval_id,
            result.plan.plan_hash,
            result.approval_expires_at or 0,
            tuple(str(a.get("type")) for a in actions),
        )
    ]


def _log_effects(plan_hash: str | None, effects: RunEndEffects) -> None:
    """Structured entry per created approval. Extras are dropped, so data is inline."""
    if effects.approval_id is None:
        return
    _log.info(
        "approval created approval_id=%s plan_id=%s plan_hash=%s superseded=%s",
        effects.approval_id,
        effects.plan_id,
        plan_hash,
        ",".join(map(str, effects.superseded_approval_ids)) or "-",
    )
