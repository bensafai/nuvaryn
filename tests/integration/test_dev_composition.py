"""`nvrn dev` serves the webhook API next to worker and scheduler until the stop event."""

from __future__ import annotations

import socket
from pathlib import Path

import anyio
import httpx
import pytest

from nuvaryn.runtime.roles import serve_dev
from nuvaryn.settings import Settings, load_settings

pytestmark = pytest.mark.anyio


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

    with anyio.fail_after(20):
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
