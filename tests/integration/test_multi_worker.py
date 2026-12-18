"""Several workers on one PostgreSQL ledger: every run is processed once, and an expired lease
makes a run claimable by another worker."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from sqlalchemy import select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlEventInbox, SqlLedger
from nuvaryn.agents.registry import load_registry
from nuvaryn.ingestion.dispatcher import Dispatcher
from nuvaryn.ingestion.domain.events import IncomingEvent
from nuvaryn.orchestration.domain.budget import budget_day
from nuvaryn.orchestration.ports import Claimed
from nuvaryn.runtime.clock import SystemClock
from nuvaryn.runtime.roles import serve_worker
from nuvaryn.settings import Settings, load_settings
from nuvaryn.testing.databases import database_url, engine_for
from nuvaryn.types import usd_to_nanos

from .test_roles import _fake_models  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.postgres
WORKERS = 3
RUNS = 12


@pytest.fixture
async def pg(
    request: pytest.FixtureRequest, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[Settings, SqlLedger]]:
    async with database_url(request.config, "postgres", tmp_path) as url:
        engine = engine_for(url)
        await upgrade_head(engine)
        monkeypatch.setenv("NUVARYN_WORKER__CLAIM_POLL_S", "0.05")
        monkeypatch.setenv("NUVARYN_DISPATCH__POLL_INTERVAL_S", "0.05")
        monkeypatch.setattr("nuvaryn.runtime.roles.role_models", _fake_models)
        loaded = load_settings(project, profile="dev").settings
        database = loaded.database.model_copy(update={"url": url})
        try:
            yield loaded.model_copy(update={"database": database}), SqlLedger(engine, SystemClock())
        finally:
            await engine.dispose()


async def _store(ledger: SqlLedger, key: str, work_key: str | None = None) -> None:
    clock = SystemClock()
    await SqlEventInbox(ledger, clock).store(
        IncomingEvent(
            source="manual",
            source_instance="cli",
            delivery_id=key,
            event_type="manual",
            actor=None,
            event_time=clock.now(),
            payload={"key": work_key or key},  # manual work key: triage:manual/<key>
            target_agent="triage",
            trace_id=key,
        )
    )


async def _runs(ledger: SqlLedger) -> list[dict[str, Any]]:
    async with ledger.engine.connect() as conn:
        result = await conn.execute(select(s.runs).order_by(s.runs.c.id))
        return [dict(m) for m in result.mappings()]


async def _workers_until_settled(
    settings: Settings, project: Path, ledger: SqlLedger, n: int
) -> None:
    stop = anyio.Event()
    with anyio.fail_after(30):
        async with anyio.create_task_group() as tg:
            for _ in range(WORKERS):
                tg.start_soon(serve_worker, settings, project, stop)
            while True:  # polling the ledger: no in-process event marks a settled run
                if [r["state"] for r in await _runs(ledger)] == ["proposed"] * n:
                    break
                await anyio.sleep(0.1)
            stop.set()


async def test_parallel_workers_process_every_run_once(
    project: Path, pg: tuple[Settings, SqlLedger]
) -> None:
    settings, ledger = pg
    for n in range(RUNS):
        await _store(ledger, f"k-{n}")

    await _workers_until_settled(settings, project, ledger, RUNS)

    runs = await _runs(ledger)
    assert len(runs) == RUNS
    assert {r["attempt_count"] for r in runs} == {1}
    assert {r["lease_owner"] for r in runs} == {None}


async def test_dispatch_and_claim_on_one_work_item_do_not_deadlock(
    project: Path, pg: tuple[Settings, SqlLedger]
) -> None:
    settings, ledger = pg
    for n in range(RUNS):
        await _store(ledger, f"same-{n}", work_key="same")
    stop = anyio.Event()
    events: list[str] = []
    with anyio.fail_after(30):
        async with anyio.create_task_group() as tg:  # a deadlock aborts a worker: the group fails
            for _ in range(WORKERS):
                tg.start_soon(serve_worker, settings, project, stop)
            while True:  # polling the ledger: no in-process event marks a settled ledger
                async with ledger.engine.connect() as conn:
                    result = await conn.execute(select(s.trigger_events.c.state))
                    events = list(result.scalars())
                states = {r["state"] for r in await _runs(ledger)}
                # a follow-up run waits out the dispatch cooldown in `queued`
                if "received" not in events and "proposed" in states and "running" not in states:
                    break
                await anyio.sleep(0.1)
            stop.set()

    assert len(events) == RUNS


async def test_expired_lease_makes_the_run_claimable_by_another_worker(
    project: Path, pg: tuple[Settings, SqlLedger]
) -> None:
    settings, ledger = pg
    await _store(ledger, "crashed")
    contracts = {name: reg.contract for name, reg in load_registry(settings).items()}
    await Dispatcher(ledger, contracts, SystemClock(), "dispatcher:test").dispatch_pending()
    now = SystemClock().now()
    async with ledger.transaction() as session:  # a worker that claims, then dies silently
        claimed = await session.claim_next_run(
            "crashed-worker",
            now,
            now + 200_000,
            budget_day(now, settings.budget.timezone),
            usd_to_nanos(settings.budget.daily_cap_usd),
        )
    assert isinstance(claimed, Claimed)

    await _workers_until_settled(settings, project, ledger, 1)

    [run] = await _runs(ledger)
    assert run["attempt_count"] == 2  # the dead attempt was settled, a live worker retried
