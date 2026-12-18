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

from nuvaryn.orchestration.ports import Clock, ProcessLeaseLedger
from nuvaryn.settings.models import WorkerSettings

WORKER_SINGLETON = "worker_singleton"
_US = 1_000_000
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
        """Heartbeat renewal. A lost lease stops claiming: another worker owns the ledger now."""
        token = self._token
        while token is not None and not stop.is_set():
            await self._clock.sleep_until(self._clock.now() + self._settings.heartbeat_s * _US)
            async with self._ledger.transaction() as session:
                held = await session.renew_process_lease(
                    WORKER_SINGLETON,
                    token,
                    self._clock.now() + self._settings.lease_s * _US,
                )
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

    async def serve(self, stop: anyio.Event) -> None:
        if self._singleton is not None:
            await self._singleton.acquire()  # WorkerSingletonHeld before any claim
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
    while not stop.is_set():
        if not await step():
            with anyio.move_on_after(idle_s):
                await stop.wait()
