"""Windows graceful shutdown: CTRL_BREAK_EVENT reaches the
process as SIGBREAK, the worker stops claiming and releases its leases, uvicorn exits cleanly.

Runs only on Windows (the CI matrix), never on the macOS or Linux runners.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select

from nuvaryn.adapters.ledger import schema as s

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="CTRL_BREAK_EVENT is Windows only")
GRACE_S = 2
START_S = 30
# Windows-only constants, read via getattr so type checking on other platforms stays clean.
NEW_GROUP: int = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
CTRL_BREAK: int = getattr(signal, "CTRL_BREAK_EVENT", 0)


def _start(project: Path, role: str, port: int) -> subprocess.Popen[bytes]:
    env = os.environ | {
        "NUVARYN_PROFILE": "dev",
        "NUVARYN_API__PORT": str(port),
        "NUVARYN_WORKER__SHUTDOWN_GRACE_S": str(GRACE_S),
        "NUVARYN_PROVIDERS__OPENAI__API_KEY": "offline",  # models.offline: never used for a call
        "PYTHONPATH": str(project),
    }
    return subprocess.Popen(  # noqa: S603  # fixed argv: this interpreter and nvrn
        [sys.executable, "-m", "nuvaryn", "--settings", str(project / "nuvaryn.toml"), role],
        cwd=project,
        env=env,
        creationflags=NEW_GROUP,
    )


def _break(proc: subprocess.Popen[bytes], ready: Callable[[], bool]) -> int:
    """Signals once the role is up: before its handler is installed, Windows ends the process."""
    deadline = time.monotonic() + START_S
    while not ready():
        assert proc.poll() is None, "the role exited before the signal"
        assert time.monotonic() < deadline, f"the role is not up after {START_S} s"
        time.sleep(0.1)
    proc.send_signal(CTRL_BREAK)
    return proc.wait(timeout=GRACE_S + 15)


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_ctrl_break_stops_the_worker_and_releases_its_leases(project: Path) -> None:
    pytest.importorskip("openai")  # the configured role resolves an OpenAI model at startup
    engine = create_engine(f"sqlite:///{project / 'var' / 'ledger.db'}")

    def holds_the_lease() -> bool:
        with engine.connect() as conn:
            return any(conn.execute(select(s.process_leases.c.owner)).scalars())

    assert _break(_start(project, "worker", _port()), holds_the_lease) == 0

    with engine.connect() as conn:
        owners = conn.execute(select(s.process_leases.c.owner)).scalars().all()
        run_owners = conn.execute(select(s.runs.c.lease_owner)).scalars().all()
    engine.dispose()
    assert set(owners) <= {None}
    assert set(run_owners) <= {None}


def test_ctrl_break_stops_uvicorn_cleanly(project: Path) -> None:
    port = _port()
    proc = _start(project, "serve", port)

    def connects() -> bool:
        try:
            # Windows retries a refused loopback connection for about 2 s before it reports it
            socket.create_connection(("127.0.0.1", port), timeout=10).close()
        except ConnectionRefusedError:
            return False
        return True

    assert _break(proc, connects) == 0
    assert not connects()  # the port is closed again
