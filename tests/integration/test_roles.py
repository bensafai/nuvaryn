"""`nvrn serve`, `nvrn worker`, `nvrn scheduler` each run one role, and a second worker on
SQLite refuses to start through the `worker_singleton` process lease."""

from __future__ import annotations

import socket
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from sqlalchemy import func, select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.runtime.roles import serve_api, serve_scheduler, serve_worker
from nuvaryn.settings import Settings, load_settings

from .conftest import MODULE, run_cli

MANUAL = '"triggers": [{"kind": "manual"}]'
SCHEDULE = (
    '"triggers": [{"kind": "manual"}, {"kind": "schedule", "name": "m", "cron": "* * * * *"}]'
)
START_S = 60  # a limit for a loaded CI runner, reached only when the role never gets there
type Role = Callable[[Settings, Path, anyio.Event], Coroutine[Any, Any, None]]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def settings(project: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("NUVARYN_API__HOST", "127.0.0.1")
    monkeypatch.setenv("NUVARYN_API__PORT", str(_free_port()))
    monkeypatch.setenv("NUVARYN_WORKER__CLAIM_POLL_S", "0.05")
    monkeypatch.setenv("NUVARYN_DISPATCH__POLL_INTERVAL_S", "0.05")
    monkeypatch.setattr("nuvaryn.runtime.roles.role_models", _fake_models)
    module = project / f"{MODULE}.py"
    module.write_text(module.read_text(encoding="utf-8").replace(MANUAL, SCHEDULE), "utf-8")
    return load_settings(project, profile="dev").settings


def _fake_models(settings: Settings, *, stand_in: bool = False) -> dict[str, Any]:
    from nuvaryn.testing.runtime import make_fake_model

    plan = {"conclusion": "c", "actions": [{"type": "note", "params": {"text": "x"}}]}
    return {"default": make_fake_model(settings, custom_output_args=plan)}


async def _rows(project: Path, table: Any, *where: Any) -> list[dict[str, Any]]:
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{project / 'var' / 'ledger.db'}")
    try:
        async with engine.connect() as conn:
            result = await conn.execute(select(table).where(*where))
            return [dict(m) for m in result.mappings()]
    finally:
        await engine.dispose()


async def _run_until(
    role: Role, settings: Settings, project: Path, *reached: Callable[[], Awaitable[Any]]
) -> None:
    """Run the role until each condition was true once, in order, then stop it."""
    stop = anyio.Event()
    with anyio.fail_after(START_S):
        async with anyio.create_task_group() as tg:
            tg.start_soon(role, settings, project, stop)
            for condition in reached:
                while not await condition():  # noqa: ASYNC110  # the state is in the database
                    await anyio.sleep(0.05)
            stop.set()


async def _api_up(settings: Settings) -> bool:
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{settings.api.port}") as client:
            return (await client.get("/healthz")).status_code == 200
    except httpx.ConnectError:
        return False


async def test_serve_runs_only_the_api(project: Path, settings: Settings) -> None:
    assert run_cli(project, "dispatch", "triage")[0] == 0

    async def idle() -> bool:
        await anyio.sleep(0.5)  # ten poll intervals in which a dispatcher would have acted
        return True

    await _run_until(serve_api, settings, project, lambda: _api_up(settings), idle)

    assert [r["state"] for r in await _rows(project, s.runs)] == []  # nobody dispatched
    assert await _rows(project, s.trigger_events, s.trigger_events.c.source == "schedule") == []
    assert await _rows(project, s.process_leases) == []


async def test_worker_dispatches_runs_and_holds_then_releases_the_singleton(
    project: Path, settings: Settings
) -> None:
    assert run_cli(project, "dispatch", "triage")[0] == 0
    seen: list[dict[str, Any]] = []

    async def holds_the_lease() -> bool:
        seen.extend(await _rows(project, s.process_leases))
        return bool(seen)

    async def proposed() -> bool:
        assert not await _api_up(settings)
        return [r["state"] for r in await _rows(project, s.runs)] == ["proposed"]

    await _run_until(serve_worker, settings, project, holds_the_lease, proposed)

    assert await _rows(project, s.trigger_events, s.trigger_events.c.source == "schedule") == []
    assert [(r["name"], r["owner"] is not None) for r in seen] == [("worker_singleton", True)]
    [released] = await _rows(project, s.process_leases)
    assert released["owner"] is None


async def test_scheduler_stores_schedule_events_and_runs_nothing(
    project: Path, settings: Settings
) -> None:
    await _run_until(serve_scheduler, settings, project, lambda: _rows(project, s.trigger_events))

    events = await _rows(project, s.trigger_events)  # two when a minute begins in between
    assert {(e["source"], e["state"]) for e in events} == {("schedule", "received")}
    assert await _rows(project, s.runs) == []


async def test_second_worker_on_sqlite_refuses_and_names_postgresql(
    project: Path, settings: Settings
) -> None:
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{project / 'var' / 'ledger.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(
                s.process_leases.insert().values(
                    name="worker_singleton", owner="other", fencing_token=1, expires_at=2**62
                )
            )
            count = await conn.execute(select(func.count()).select_from(s.process_leases))
            assert count.scalar() == 1
    finally:
        await engine.dispose()

    code, _, err = run_cli(project, "worker")

    assert code == 6
    assert "PostgreSQL" in err
