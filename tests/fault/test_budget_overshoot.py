"""0 instants where `spent_nanos + reserved_nanos` exceed the daily cap, with 12 workers
on PostgreSQL and 12 concurrent runs in one SQLite worker, a quarter of attempts crashing between
call record open and close.

Each PostgreSQL worker has its own engine and connection pool, as a separate process would, and a
second PostgreSQL case runs the workers as separate OS processes (this file run as a script). A
crashed attempt writes nothing more: its lease expires and recovery settles its reservation.
"""

from __future__ import annotations

import os
import random
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path

import anyio
import pytest
from anyio.abc import Process
from sqlalchemy import func, select

from contract.ledger.seed import DAY, T0, queue_run
from contract.ledger.test_claims import _record  # pyright: ignore[reportPrivateUsage]
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.orchestration.ports import Blocked, Claimed, RunResult
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.databases import Database, database_url, engine_for
from nuvaryn.types import CallActuals, FencedRef, StaleFencingToken

pytestmark = pytest.mark.budget_overshoot
WORKERS = 12
RUNS = 60
RUN_WORST = 1_000  # reserved per attempt: the cap admits 5 attempts at once
CALL_WORST = 10
CAP = 5_000
LEASE_US = 50_000
CRASH_RATE = 0.25
OPEN = ("queued", "budget_blocked", "running")
_START = time.monotonic_ns()
_EPOCH_US: list[int] = []  # set in worker processes: one wall-clock origin shared by all of them
BLOCKED: list[int] = []  # claims the cap refused


def _now() -> int:
    if _EPOCH_US:
        return T0 + time.time_ns() // 1_000 - _EPOCH_US[0]
    return T0 + (time.monotonic_ns() - _START) // 1_000


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
async def url(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[str]:
    database: Database = request.param
    async with database_url(request.config, database, tmp_path) as url:
        engine = engine_for(url)
        await upgrade_head(engine)
        await engine.dispose()
        yield url


async def _attempt(ledger: SqlLedger, name: str, rng: random.Random) -> bool:
    """One claim and attempt. False when nothing was claimable."""
    now = _now()
    async with ledger.transaction() as session:
        await session.recover_expired_runs(now, 10)
    async with ledger.transaction() as session:
        claimed = await session.claim_next_run(name, now, now + LEASE_US, DAY, CAP)
    if isinstance(claimed, Blocked):
        BLOCKED.append(claimed.run_id)
    if not isinstance(claimed, Claimed):
        return False
    ref = FencedRef(claimed.run.id, claimed.fencing_token)
    try:
        async with ledger.transaction() as session:
            record = _record(ref, claimed.reservation_id, CALL_WORST)
            call = await session.open_call_record(ref, record)
        await anyio.sleep(rng.random() * 0.005)
        if rng.random() < CRASH_RATE:
            return True  # crash: no close, no run end, no release
        async with ledger.transaction() as session:
            actual = CallActuals("test", "test", 1, 1, actual_nanos=rng.randint(1, CALL_WORST))
            await session.close_call_record(call, actual)
            await session.write_run_result(ref, RunResult("completed_noop", claimed.attempt_no))
    except StaleFencingToken:
        pass  # the lease expired during the pause: recovery owns the attempt now
    return True


async def _fill_cap(ledger: SqlLedger) -> None:
    """Claims that crash at once and use up the cap, then one it refuses. Contention between the
    workers alone depends on how fast the machine is."""
    for _ in range(CAP // RUN_WORST):
        async with ledger.transaction() as session:
            claimed = await session.claim_next_run("crashed", T0, T0 + LEASE_US, DAY, CAP)
        assert isinstance(claimed, Claimed)
    async with ledger.transaction() as session:
        refused = await session.claim_next_run("refused", T0, T0 + LEASE_US, DAY, CAP)
    assert isinstance(refused, Blocked)
    BLOCKED.append(refused.run_id)


async def _worker(ledger: SqlLedger, name: str, done: anyio.Event) -> None:
    rng = random.Random(name)  # noqa: S311  # reproducible pauses and crashes, not secrets
    while not done.is_set():
        if not await _attempt(ledger, name, rng):
            await anyio.sleep(0.002)


async def _watch(
    ledger: SqlLedger,
    done: anyio.Event,
    peaks: list[int],
    procs: tuple[Process, ...] = (),
) -> None:
    d, r = s.budget_days, s.runs
    while True:
        for proc in procs:  # its stderr is inherited: pytest shows it with the failure
            if proc.returncode is not None:
                pytest.fail(f"worker process exited early with {proc.returncode}")
        async with ledger.engine.connect() as conn:
            total = (
                await conn.execute(select(func.max(d.c.spent_nanos + d.c.reserved_nanos)))
            ).scalar()
            open_runs = (
                await conn.execute(select(func.count()).where(r.c.state.in_(OPEN)))
            ).scalar_one()
        peaks.append(total or 0)
        if open_runs == 0:
            done.set()
            return
        await anyio.sleep(0.001)


async def test_no_cap_overshoot_under_concurrency_and_crashes(url: str) -> None:
    BLOCKED.clear()
    postgres = not url.startswith("sqlite")
    engines = [engine_for(url) for _ in range(WORKERS if postgres else 1)]
    ledgers = [SqlLedger(engine, ControllableClock(T0)) for engine in engines]
    try:
        for n in range(RUNS):
            await queue_run(ledgers[0], f"r-{n}", worst=RUN_WORST)
        await _fill_cap(ledgers[0])
        done = anyio.Event()
        peaks: list[int] = []
        with anyio.fail_after(60):
            async with anyio.create_task_group() as tg:
                tg.start_soon(_watch, ledgers[0], done, peaks)
                for n in range(WORKERS):  # SQLite: 12 concurrent runs on one engine
                    tg.start_soon(_worker, ledgers[n % len(ledgers)], f"w-{n}", done)

        async with engines[0].connect() as conn:
            states = (await conn.execute(select(s.runs.c.state))).scalars().all()
            crashed = (
                await conn.execute(
                    select(func.count()).where(s.run_state_history.c.reason == "lease_expired")
                )
            ).scalar_one()
    finally:
        for engine in engines:
            await engine.dispose()

    assert len(states) == RUNS
    assert crashed > 0  # crash injection reached recovery
    assert max(peaks) <= CAP
    assert BLOCKED  # the cap was actually contended


@pytest.mark.postgres
async def test_no_cap_overshoot_with_worker_processes(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    async with database_url(request.config, "postgres", tmp_path) as url:
        engine = engine_for(url)
        await upgrade_head(engine)
        ledger = SqlLedger(engine, ControllableClock(T0))
        try:
            for n in range(RUNS):
                await queue_run(ledger, f"r-{n}", worst=RUN_WORST)
            await _fill_cap(ledger)
            env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])}
            epoch = str(time.time_ns() // 1_000)
            procs = tuple(
                [
                    await anyio.open_process(
                        [sys.executable, __file__, url, f"p-{n}", epoch], env=env, stderr=None
                    )
                    for n in range(WORKERS)
                ]
            )
            done = anyio.Event()
            peaks: list[int] = []
            try:
                with anyio.fail_after(120):
                    await _watch(ledger, done, peaks, procs)
            finally:
                for proc in procs:
                    proc.kill()
                    await proc.wait()
            async with engine.connect() as conn:
                states = (await conn.execute(select(s.runs.c.state))).scalars().all()
                crashed = (
                    await conn.execute(
                        select(func.count()).where(s.run_state_history.c.reason == "lease_expired")
                    )
                ).scalar_one()
                h = s.run_state_history
                blocked = (
                    await conn.execute(select(func.count()).where(h.c.to_state == "budget_blocked"))
                ).scalar_one()
        finally:
            await engine.dispose()

    assert len(states) == RUNS
    assert crashed > 0
    assert max(peaks) <= CAP
    assert blocked > 0  # the cap was actually contended


async def _process_main(url: str, name: str) -> None:
    ledger = SqlLedger(engine_for(url), ControllableClock(T0))
    await _worker(ledger, name, anyio.Event())  # runs until the test kills the process


if __name__ == "__main__":
    _EPOCH_US.append(int(sys.argv[3]))
    anyio.run(_process_main, sys.argv[1], sys.argv[2])
