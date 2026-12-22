"""Worker slots and the singleton heartbeat survive a short ledger outage."""

from __future__ import annotations

from typing import Any, cast

import anyio
import pytest

from nuvaryn.orchestration.worker import SingletonLease, Worker
from nuvaryn.settings.models import WorkerSettings
from nuvaryn.testing.clock import ControllableClock

pytestmark = pytest.mark.anyio


async def test_a_failing_step_is_logged_and_retried_while_other_slots_go_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stop = anyio.Event()
    calls: list[str] = []

    async def flaky() -> bool:
        calls.append("run")
        if calls.count("run") < 3:
            raise ConnectionError("database restarting")
        stop.set()
        return True

    async def idle() -> bool:
        calls.append("idle")
        return False

    settings = WorkerSettings(run_slots=1, executor_slots=1, claim_poll_s=0.01)
    worker = Worker(
        settings, run_step=flaky, execution_step=idle, housekeeping_step=idle, housekeeping_s=0.01
    )
    with anyio.fail_after(5):
        await worker.serve(stop)

    assert calls.count("run") == 3
    assert "database restarting" in caplog.text


class _LeaseLedger:
    """Grants the lease, then fails every renewal."""

    def __init__(self) -> None:
        self.renewals = 0

    def transaction(self) -> _LeaseLedger:
        return self

    async def __aenter__(self) -> _LeaseLedger:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def acquire_process_lease(self, *_: object) -> int:
        return 1

    async def renew_process_lease(self, *_: object) -> bool:
        self.renewals += 1
        raise ConnectionError("database restarting")


async def test_the_singleton_heartbeat_retries_until_its_lease_expires() -> None:
    ledger, clock, stop = _LeaseLedger(), ControllableClock(0), anyio.Event()
    settings = WorkerSettings(lease_s=60, heartbeat_s=20)
    lease = SingletonLease(cast(Any, ledger), clock, "w", settings)
    await lease.acquire()

    stopped: list[bool] = []
    with anyio.fail_after(5):
        async with anyio.create_task_group() as tg:
            tg.start_soon(lease.hold, stop)
            for _ in range(3):
                await anyio.sleep(0.01)
                await clock.advance(20)
                await anyio.sleep(0.01)
                stopped.append(stop.is_set())

    assert stopped == [False, False, True]
    assert ledger.renewals == 3
