"""An execution holder paused past its lease writes nothing and sends nothing once another
worker took the execution over.

Two pause points: before the attempt commit (the stale `begin_attempt` is fenced out) and between
that commit and the pre-send lease check (the monotonic check refuses to send). The residual window
between a passed pre-send check and the send itself is excluded: there the call timeout bounds it.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import pytest
from sqlalchemy import select

from integration.test_executor_protocol import _approve  # pyright: ignore[reportPrivateUsage]
from integration.test_run_limits import T0  # pyright: ignore[reportPrivateUsage]
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import MockExecutor
from nuvaryn.governance.executor_loop import ExecutorLoop
from nuvaryn.governance.ports import ExecutionContext
from nuvaryn.settings.models import Settings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.databases import Database, database_url, engine_for
from nuvaryn.types import FencedRef

pytestmark = pytest.mark.stale_holder
SETTINGS = Settings.model_validate({"budget": {"daily_cap_usd": "1"}})
LEASE_S = SETTINGS.worker.lease_s
TABLES = (s.executions, s.execution_attempts, s.execution_receipts)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
async def ledger(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[SqlLedger]:
    database: Database = request.param
    async with database_url(request.config, database, tmp_path) as url:
        engine = engine_for(url)
        await upgrade_head(engine)
        yield SqlLedger(engine, ControllableClock(T0))
        await engine.dispose()


class Gate:
    def __init__(self) -> None:
        self.reached, self.release = anyio.Event(), anyio.Event()

    async def pause(self) -> None:
        self.reached.set()
        await self.release.wait()


class PausedProcess(ExecutorLoop):
    """The holder process is paused as a whole: its lease heartbeat stalls with the step."""

    def __init__(self, gate: Gate, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.gate = gate

    async def _renew(self, ref: FencedRef, scope: anyio.CancelScope) -> None:
        await self.gate.release.wait()
        await super()._renew(ref, scope)


class PausedBeforeAttempt(MockExecutor):
    """Pauses in the precondition check, which runs before the attempt commit."""

    def __init__(self, gate: Gate) -> None:
        super().__init__("note")
        self.gate = gate

    async def check_preconditions(self, params: Any, ctx: ExecutionContext) -> Any:
        await self.gate.pause()
        return await super().check_preconditions(params, ctx)


class PausedAfterAttempt:
    """The holder's ledger: pauses after the transaction that committed `begin_attempt`."""

    def __init__(self, ledger: SqlLedger, gate: Gate) -> None:
        self._ledger, self._gate = ledger, gate

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[Any]:
        began: list[bool] = []
        async with self._ledger.transaction() as session:
            original = session.begin_attempt

            async def begin_attempt(*args: Any) -> Any:
                began.append(True)
                return await original(*args)

            session.begin_attempt = begin_attempt  # type: ignore[method-assign]
            yield session
        if began:
            await self._gate.pause()


async def _snapshot(ledger: SqlLedger) -> list[list[dict[str, Any]]]:
    async with ledger.engine.connect() as conn:
        return [
            [dict(r) for r in (await conn.execute(select(t).order_by(t.c.id))).mappings()]
            for t in TABLES
        ]


async def _stale_holder_is_fenced(
    ledger: SqlLedger, holder: ExecutorLoop, sent_by_holder: MockExecutor, gate: Gate
) -> None:
    clock: ControllableClock = holder._clock  # type: ignore[assignment] # pyright: ignore[reportPrivateUsage]
    taker_executor = MockExecutor("note")
    taker = ExecutorLoop(
        ledger, clock, {"limited": {"note": taker_executor}}, worker_id="b", settings=SETTINGS
    )
    before: list[list[dict[str, Any]]] = []
    async with anyio.create_task_group() as tg:
        tg.start_soon(holder.run_once)
        with anyio.fail_after(10):
            await gate.reached.wait()
        await clock.advance(LEASE_S + 1)  # the holder's lease expires while it is paused
        assert await taker.run_once() is not None
        before = await _snapshot(ledger)
        gate.release.set()
    assert await _snapshot(ledger) == before  # 0 writes by the stale token
    assert sent_by_holder.sends == []  # 0 sends by the stale token


async def test_pause_before_the_attempt_commit(ledger: SqlLedger) -> None:
    clock = ControllableClock(T0)
    gate = Gate()
    executor = PausedBeforeAttempt(gate)
    await _approve(ledger, clock, [executor])
    holder = PausedProcess(
        gate, ledger, clock, {"limited": {"note": executor}}, worker_id="a", settings=SETTINGS
    )
    await _stale_holder_is_fenced(ledger, holder, executor, gate)


async def test_pause_between_the_attempt_commit_and_the_pre_send_check(ledger: SqlLedger) -> None:
    clock = ControllableClock(T0)
    gate = Gate()
    executor = MockExecutor("note")
    await _approve(ledger, clock, [executor])
    readings = iter([0.0, LEASE_S + 1.0])  # at claim, at the pre-send check after the pause
    holder = PausedProcess(
        gate,
        PausedAfterAttempt(ledger, gate),  # pyright: ignore[reportArgumentType]
        clock,
        {"limited": {"note": executor}},
        worker_id="a",
        settings=SETTINGS,
        monotonic=lambda: next(readings),
    )
    await _stale_holder_is_fenced(ledger, holder, executor, gate)
