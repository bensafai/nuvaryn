"""`nvrn dev` serves the webhook API next to worker and scheduler until the stop event."""

from __future__ import annotations

import re
import socket
from pathlib import Path

import anyio
import httpx
import pytest
import typer

from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.cli.commands.runtime import Role, run_role
from nuvaryn.cli.errors import ExitCode
from nuvaryn.orchestration.worker import WORKER_SINGLETON
from nuvaryn.runtime.clock import SystemClock
from nuvaryn.runtime.roles import ledger_engine, serve_api, serve_dev
from nuvaryn.settings import Settings, load_settings

pytestmark = pytest.mark.anyio
START_S = 60  # a limit for a loaded CI runner, reached only when the API never answers


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _no_models(settings: Settings, *, stand_in: bool = False) -> dict[str, object]:
    return {}


async def test_dev_serves_healthz_and_readyz_until_stop(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = _free_port()
    monkeypatch.setenv("NUVARYN_API__HOST", "127.0.0.1")
    monkeypatch.setenv("NUVARYN_API__PORT", str(port))
    monkeypatch.setattr("nuvaryn.runtime.roles.role_models", _no_models)  # no provider extra
    settings = load_settings(project, profile="dev").settings
    stop = anyio.Event()
    statuses: dict[str, int] = {}

    with anyio.fail_after(START_S):
        async with anyio.create_task_group() as tg:
            tg.start_soon(serve_dev, settings, project, stop)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
                while not statuses:
                    try:
                        statuses["healthz"] = (await client.get("/healthz")).status_code
                    except httpx.ConnectError:
                        await anyio.sleep(0.05)
                statuses["readyz"] = (await client.get("/readyz")).status_code
            stop.set()

    assert statuses == {"healthz": 200, "readyz": 200}


@pytest.mark.parametrize("role", [serve_api, serve_dev], ids=["serve", "dev"])
def test_exits_with_conflict_naming_api_port_when_every_port_tried_is_taken(
    role: Role,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # sync test: run_role starts its own event loop
    monkeypatch.setattr("nuvaryn.runtime.roles.role_models", _no_models)
    monkeypatch.setattr("nuvaryn.runtime.roles._DEV_PORTS", 1)  # dev tries the taken port only
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        monkeypatch.setenv("NUVARYN_API__HOST", "127.0.0.1")
        monkeypatch.setenv("NUVARYN_API__PORT", str(port))
        settings = load_settings(project, profile="dev").settings
        with pytest.raises(typer.Exit) as exited:
            run_role(role, settings, project)

    assert exited.value.exit_code == ExitCode.CONFLICT
    err = capsys.readouterr().err
    assert f"127.0.0.1:{port}" in err
    assert "api.port" in err
    assert "Traceback" not in err
    assert "Task was destroyed" not in err


async def test_dev_moves_to_the_next_free_port_and_logs_it(
    project: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("nuvaryn.runtime.roles.role_models", _no_models)
    stop = anyio.Event()
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        monkeypatch.setenv("NUVARYN_API__HOST", "127.0.0.1")
        monkeypatch.setenv("NUVARYN_API__PORT", str(port))
        settings = load_settings(project, profile="dev").settings
        status, url = 0, ""
        with anyio.fail_after(START_S):
            async with anyio.create_task_group() as tg:
                tg.start_soon(serve_dev, settings, project, stop)
                while True:
                    if found := re.search(r"listens on (http://\S+) instead", caplog.text):
                        url = found[1]
                        break
                    await anyio.sleep(0.05)
                async with httpx.AsyncClient(base_url=url) as client:
                    while not status:
                        try:
                            status = (await client.get("/healthz")).status_code
                        except httpx.ConnectError:
                            await anyio.sleep(0.05)
                stop.set()

    assert f"127.0.0.1:{port} is in use" in caplog.text
    assert url != f"http://127.0.0.1:{port}"
    assert status == 200


async def _hold_worker_singleton(settings: Settings, root: Path) -> None:
    engine = ledger_engine(settings, root)
    try:
        now = SystemClock().now()
        async with SqlLedger(engine, SystemClock()).transaction() as session:
            token = await session.acquire_process_lease(
                WORKER_SINGLETON, "other-worker", now, now + 3_600_000_000
            )
        assert token is not None
    finally:
        await engine.dispose()


def test_dev_exits_with_conflict_when_another_worker_holds_the_ledger(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("nuvaryn.runtime.roles.role_models", _no_models)
    monkeypatch.setenv("NUVARYN_API__HOST", "127.0.0.1")
    monkeypatch.setenv("NUVARYN_API__PORT", str(_free_port()))
    settings = load_settings(project, profile="dev").settings
    anyio.run(_hold_worker_singleton, settings, project)

    with pytest.raises(typer.Exit) as exited:
        run_role(serve_dev, settings, project)

    assert exited.value.exit_code == ExitCode.CONFLICT
    err = capsys.readouterr().err
    assert "another worker holds this SQLite ledger" in err
    assert "Traceback" not in err
