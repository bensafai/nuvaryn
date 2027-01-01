"""Executor loop: claims one approved action at a time and runs the attempt protocol
."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

import anyio

from nuvaryn import hooks
from nuvaryn.governance.domain.execution_policy import (
    ReceiptStatus,
    after_outcome,
    attempt_kind,
    backoff_s,
)
from nuvaryn.governance.ports import (
    Ambiguous,
    Applied,
    ClaimedExecution,
    ExecutionChange,
    ExecutionContext,
    ExecutionLedger,
    ExecutorAdapter,
    NotApplied,
    PermanentFailure,
    PreconditionResult,
    Receipt,
    ReconcileResult,
    RetryableFailure,
    SendResult,
    Success,
    Undetermined,
)
from nuvaryn.governance.service import executed
from nuvaryn.orchestration.ports import Clock
from nuvaryn.runtime.logging import redactor, secret_values
from nuvaryn.runtime.outcome import write_outcome
from nuvaryn.settings import Settings
from nuvaryn.types import FencedRef, Micros, StaleFencingToken

log = logging.getLogger(__name__)

_MAX_TEXT = 500  # characters of an executor error or skip reason in the ledger

type Executors = Mapping[str, Mapping[str, ExecutorAdapter[Any]]]  # agent -> action type -> adapter


def _text(value: object) -> str | None:
    """Project code is not type-checked: it may return a numeric id or an exception."""
    return None if value is None else str(value)


def _seconds(value: object) -> float | None:
    """A wait from project code, such as a raw header value. None if unusable: normal backoff."""
    try:
        seconds = float(str(value))
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) else None


def _receipt(result: SendResult | ReconcileResult) -> Receipt:
    match result:
        case Success(external_ref=ref):
            return Receipt("success", external_ref=_text(ref))
        case RetryableFailure(error=error, retry_after_s=retry_after_s):
            return Receipt(
                "retryable_failure", error=_text(error), retry_after_s=_seconds(retry_after_s)
            )
        case PermanentFailure(error=error):
            return Receipt("permanent_failure", error=_text(error))
        case Ambiguous(error=error):
            return Receipt("ambiguous", error=_text(error))
        case Applied(ref=ref):
            return Receipt("reconciled_applied", external_ref=_text(ref))
        case NotApplied():
            return Receipt("reconciled_not_applied")
        case Undetermined(error=error, retry_after_s=wait_s):
            return Receipt(
                "reconcile_undetermined", error=_text(error), retry_after_s=_seconds(wait_s)
            )
        case _:  # project code is not type-checked at run time
            raise TypeError(f"executor returned {type(result).__name__}, not a result type")


class ExecutorLoop:
    def __init__(
        self,
        ledger: ExecutionLedger,
        clock: Clock,
        executors: Executors,
        *,
        worker_id: str,
        settings: Settings,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ledger = ledger
        self._clock = clock
        self._executors = executors
        self._worker = worker_id
        self._settings = settings
        self._monotonic = monotonic
        self._redact = redactor(secret_values(settings))

    async def run_once(self) -> int | None:
        """Runs one step of one claimable execution. Its id, or None if nothing was claimable."""
        lease_s = self._settings.worker.lease_s
        started = self._monotonic()
        now = self._clock.now()
        # plans of an agent that is not loaded here, e.g. a disabled one, wait
        actions = [(agent, kind) for agent, known in self._executors.items() for kind in known]
        async with self._ledger.transaction() as session:
            job = await session.claim_next_execution(
                self._worker, now, now + lease_s * 1_000_000, actions=actions
            )
        if job is None:
            return None
        try:
            events = await self._step_with_heartbeat(job, started)
        except StaleFencingToken:
            log.warning("execution %s lost its lease", job.ref.id)
            return job.ref.id
        except anyio.get_cancelled_exc_class():
            await self._release(job.ref)
            raise
        # After the heartbeat has stopped: it finds the lease gone and would cancel a slow hook.
        await hooks.fire_all(events)
        return job.ref.id

    async def _step_with_heartbeat(
        self, job: ClaimedExecution, started: float
    ) -> Sequence[hooks.ActionExecuted]:
        """One step under a renewed lease. Returns what the `action_executed` hook must report."""
        error: BaseException | None = None
        events: Sequence[hooks.ActionExecuted] = ()
        async with anyio.create_task_group() as tg:
            tg.start_soon(self._renew, job.ref, tg.cancel_scope)
            try:
                events = await self._step(job, started)
            except anyio.get_cancelled_exc_class():
                raise  # a lost lease cancels the step: the task group absorbs it
            except BaseException as exc:  # re-raised below, not wrapped in an ExceptionGroup
                error = exc
            tg.cancel_scope.cancel()
        if error is not None:
            raise error
        return events

    async def _renew(self, ref: FencedRef, scope: anyio.CancelScope) -> None:
        """Heartbeat lease renewal, as in `RunLoop._renew`. A lost lease cancels the step, a
        failing ledger is retried until the lease has expired."""
        lease_us = self._settings.worker.lease_s * 1_000_000
        expires_at = self._clock.now() + lease_us
        while True:
            await self._clock.sleep_until(
                self._clock.now() + self._settings.worker.heartbeat_s * 1_000_000
            )
            until = self._clock.now() + lease_us
            try:
                async with self._ledger.transaction() as session:
                    await session.heartbeat_execution(ref, until)
                expires_at = until
            except StaleFencingToken:
                log.warning("execution %s lost its lease", ref.id)
                scope.cancel()
                return
            except Exception:
                log.warning("execution %s: heartbeat failed", ref.id, exc_info=True)
                if self._clock.now() >= expires_at:
                    scope.cancel()
                    return

    async def _release(self, ref: FencedRef) -> None:
        """Worker shutdown: hand the execution back now instead of at lease expiry."""
        with anyio.CancelScope(shield=True):
            try:
                async with self._ledger.transaction() as session:
                    await session.release_execution(ref, self._clock.now())
            except StaleFencingToken:
                pass  # already lost: the next claimer settles it

    async def _step(self, job: ClaimedExecution, started: float) -> Sequence[hooks.ActionExecuted]:
        cfg = self._settings.executor
        now = self._clock.now()
        if job.orphan_attempt_id is not None:
            # a receipt-less attempt may or may not have reached the target system
            lost: ReceiptStatus = (
                "reconcile_undetermined" if job.orphan_kind == "reconcile" else "ambiguous"
            )
            receipt = Receipt(lost, error="no receipt: the attempt was interrupted")
            return await self._finish(job, job.orphan_attempt_id, job.attempt_count, receipt)
        executor = self._executors[job.agent_name][job.action_type]
        kind = attempt_kind(job.effect_class, job.last_status)
        ctx = ExecutionContext(
            job.idempotency_key,
            job.attempt_count + 1,
            job.plan_hash,
            now + int(cfg.call_timeout_s * 1_000_000),
        )
        if kind == "send":
            check = await self._check(executor, job, ctx)
            if isinstance(check, RetryableFailure):  # nothing sent, but it counts as an attempt
                async with self._ledger.transaction() as session:
                    attempt_id, attempt_no = await session.begin_attempt(job.ref, kind, now)
                return await self._finish(job, attempt_id, attempt_no, _receipt(check), sent=False)
            if not check.ok:
                return await self._refuse(job, check.reason or "precondition failed", now)
        async with self._ledger.transaction() as session:  # Txn A: the attempt before the call
            attempt_id, attempt_no = await session.begin_attempt(job.ref, kind, now)
        if self._settings.worker.lease_s - (self._monotonic() - started) < cfg.call_timeout_s:
            log.warning("execution %s: lease too short to call, not sent", job.ref.id)
            # Definitive, so a receipt-less attempt is not taken as ambiguous on reclaim.
            # A skipped reconcile stays undetermined: `retryable_failure` would send unreconciled.
            status: ReceiptStatus = (
                "retryable_failure" if kind == "send" else "reconcile_undetermined"
            )
            receipt = Receipt(status, error="not sent: lease too short for the call timeout")
            return await self._finish(job, attempt_id, attempt_no, receipt, sent=False)
        receipt = await self._call(executor, job, ctx, kind == "send")
        return await self._finish(job, attempt_id, attempt_no, receipt)

    def _storable(self, text: str) -> str:
        """Text from an executor, without configured secrets and short: it may quote a request, and
        receipts are kept for good."""
        text = self._redact(text)
        return text if len(text) <= _MAX_TEXT else text[: _MAX_TEXT - 1] + "…"

    async def _refuse(
        self, job: ClaimedExecution, reason: str, now: Micros
    ) -> Sequence[hooks.ActionExecuted]:
        """A precondition said no. That proves nothing about an earlier attempt that may have taken
        effect, and may even be its result, so then a person decides."""
        reason = self._storable(reason)
        state = "reconciliation_required" if job.open_outcome else "skipped_precondition"

        async def write() -> Sequence[ExecutionChange]:
            async with self._ledger.transaction() as session:
                if not job.open_outcome:
                    return await session.skip_precondition(job.ref, reason, now)
                await session.require_reconciliation(
                    job.ref, f"an earlier attempt may have taken effect, now: {reason}", now
                )
                return ()

        skipped = await write_outcome(write)
        return [
            hooks.ActionExecuted(job.ref.id, job.action_type, state, None),
            *executed(skipped),
        ]

    async def _check(
        self, executor: ExecutorAdapter[Any], job: ClaimedExecution, ctx: ExecutionContext
    ) -> PreconditionResult | RetryableFailure:
        """The precondition result, or a retryable failure when it could not be evaluated."""
        try:
            with anyio.fail_after(self._settings.executor.call_timeout_s):
                check = await executor.check_preconditions(job.params, ctx)
            if isinstance(check, RetryableFailure):
                return check
            return PreconditionResult(check.ok, _text(check.reason))  # raises on any other type
        except Exception as exc:
            return RetryableFailure(f"preconditions not evaluated: {type(exc).__name__}: {exc}")

    async def _call(
        self,
        executor: ExecutorAdapter[Any],
        job: ClaimedExecution,
        ctx: ExecutionContext,
        send: bool,
    ) -> Receipt:
        status: ReceiptStatus = "ambiguous" if send else "reconcile_undetermined"
        try:
            with anyio.fail_after(self._settings.executor.call_timeout_s):
                if send:
                    return _receipt(await executor.send(job.params, ctx))
                return _receipt(await executor.reconcile(job.params, ctx))
        except TimeoutError:
            return Receipt(status, error="external call timed out")
        except Exception as exc:  # an executor bug must not lose the attempt outcome
            return Receipt(status, error=f"{type(exc).__name__}: {exc}")

    async def _finish(
        self,
        job: ClaimedExecution,
        attempt_id: int,
        attempt_no: int,
        receipt: Receipt,
        *,
        sent: bool = True,
    ) -> Sequence[hooks.ActionExecuted]:
        cfg = self._settings.executor
        now = self._clock.now()
        state = after_outcome(
            job.effect_class,
            receipt.status,
            attempt_count=attempt_no,
            max_attempts=job.max_attempts,
            sent=sent,
        )
        if receipt.error is not None:
            error = receipt.error
            if not sent and not error.startswith("not sent"):
                error = f"not sent: {error}"
            receipt = replace(receipt, error=self._storable(error))
        if receipt.external_ref is not None:
            receipt = replace(receipt, external_ref=self._redact(receipt.external_ref))
        retry_at = None
        if state == "pending":
            delay = backoff_s(attempt_no, base=cfg.backoff_base_s, cap=cfg.backoff_cap_s)
            retry_at = now + int(max(delay, receipt.retry_after_s or 0) * 1_000_000)

        async def write() -> Sequence[ExecutionChange]:  # Txn B: receipt and transition
            async with self._ledger.transaction() as session:
                return await session.finish_attempt(
                    job.ref, attempt_id, receipt, state, retry_at, now
                )

        skipped = await write_outcome(write)
        if state == "pending":
            return ()
        return [
            hooks.ActionExecuted(job.ref.id, job.action_type, state, receipt.external_ref),
            *executed(skipped),
        ]
