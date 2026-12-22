"""One worker process: run slots, execution slots and housekeeping until stopped.

After the stop event no slot claims new work. In-flight steps get `shutdown_grace_s` to finish,
then they are cancelled: the run loop releases its lease on cancellation with a fenced write.

On the embedded database the worker first takes the `worker_singleton` process lease,
renews it by heartbeat, stops claiming when it loses it, and releases it on exit.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

import anyio
from anyio.abc import TaskStatus

from nuvaryn.orchestration.ports import Clock, ProcessLeaseLedger
from nuvaryn.settings.models import WorkerSettings

WORKER_SINGLETON = "worker_singleton"
_US = 1_000_000
_MAX_BACKOFF_S = 30.0  # pause of a slot whose step keeps failing
_log = logging.getLogger(__name__)

type Step = Callable[[], Awaitable[object]]  # truthy: it did work (run ids start at 1)


class WorkerSingletonHeld(RuntimeError):
    """A second worker on the embedded database. The CLI exits 6."""

    def __init__(self) -> None:
        super().__init__(
            "another worker holds this SQLite ledger: SQLite allows one worker process, "
            "run several workers on PostgreSQL"
        )


class SingletonLease:
    """The `worker_singleton` row: acquire once, renew every heartbeat, release on exit."""

    def __init__(
        self, ledger: ProcessLeaseLedger, clock: Clock, owner: str, settings: WorkerSettings
    ) -> None:
        self._ledger = ledger
        self._clock = clock
        self._owner = owner
        self._settings = settings
        self._token: int | None = None

    async def acquire(self) -> None:
        now = self._clock.now()
        async with self._ledger.transaction() as session:
            self._token = await session.acquire_process_lease(
                WORKER_SINGLETON, self._owner, now, now + self._settings.lease_s * _US
            )
        if self._token is None:
            raise WorkerSingletonHeld

    async def hold(self, stop: anyio.Event) -> None:
        """Heartbeat renewal. A lost lease stops claiming: another worker owns the ledger now.
        A failing ledger is retried until the lease has expired."""
        token = self._token
        expires_at = self._clock.now() + self._settings.lease_s * _US
        while token is not None and not stop.is_set():
            await self._clock.sleep_until(self._clock.now() + self._settings.heartbeat_s * _US)
            until = self._clock.now() + self._settings.lease_s * _US
            try:
                async with self._ledger.transaction() as session:
                    held = await session.renew_process_lease(WORKER_SINGLETON, token, until)
                expires_at = until
            except Exception:
                _log.warning("worker singleton heartbeat failed", exc_info=True)
                held = self._clock.now() < expires_at
            if not held:
                _log.error("worker singleton lease lost, stopping")
                stop.set()

    async def release(self) -> None:
        if self._token is None:
            return
        with anyio.CancelScope(shield=True):
            async with self._ledger.transaction() as session:
                await session.release_process_lease(WORKER_SINGLETON, self._token)


class Worker:
    def __init__(
        self,
        settings: WorkerSettings,
        *,
        run_step: Step,
        execution_step: Step,
        housekeeping_step: Step,
        housekeeping_s: float,
        singleton: SingletonLease | None = None,
    ) -> None:
        self._settings = settings
        self._singleton = singleton
        self._slots = (
            [(run_step, settings.claim_poll_s)] * settings.run_slots
            + [(execution_step, settings.claim_poll_s)] * settings.executor_slots
            + [(housekeeping_step, housekeeping_s)]
        )

    async def serve(
        self, stop: anyio.Event, *, task_status: TaskStatus[None] = anyio.TASK_STATUS_IGNORED
    ) -> None:
        if self._singleton is not None:
            await self._singleton.acquire()  # WorkerSingletonHeld before any claim
        task_status.started()  # `nvrn dev` starts the API only once the ledger is ours
        try:
            async with anyio.create_task_group() as outer:
                outer.start_soon(self._deadline, stop, outer.cancel_scope)
                if self._singleton is not None:
                    outer.start_soon(self._singleton.hold, stop)
                async with anyio.create_task_group() as slots:
                    for step, idle_s in self._slots:
                        slots.start_soon(_slot, step, idle_s, stop)
                outer.cancel_scope.cancel()  # every slot ended within the grace period
        finally:
            if self._singleton is not None:
                await self._singleton.release()

    async def _deadline(self, stop: anyio.Event, scope: anyio.CancelScope) -> None:
        await stop.wait()
        await anyio.sleep(self._settings.shutdown_grace_s)
        scope.cancel()


async def _slot(step: Step, idle_s: float, stop: anyio.Event) -> None:
    """Run STEP until STOP. A failing step, for example during a database restart, is logged and
    retried with backoff: it must not end the other slots and their paid model calls."""
    failures = 0
    while not stop.is_set():
        try:
            pause_s = 0 if await step() else idle_s
            failures = 0
        except Exception:
            failures = min(failures + 1, 10)
            pause_s = min(idle_s * 2**failures, _MAX_BACKOFF_S)
            _log.exception("worker step failed, next try in %s s", pause_s)
        if pause_s:
            with anyio.move_on_after(pause_s):
                await stop.wait()
