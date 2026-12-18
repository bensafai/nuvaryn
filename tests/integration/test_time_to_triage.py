"""From a fresh install, simulated triage passes in under 60 s with zero external services.

The clock covers what a new user runs: `nvrn init --example github-triage` and the generated
project's offline suite. Both run as fresh processes with no NUVARYN_ or provider variables, an
empty HOME and no `uv` on PATH (so `init` skips `uv lock`, the one step that would reach PyPI).
A sitecustomize refuses every socket connection that does not go to loopback.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

GUARD = """
import socket

_connect = socket.socket.connect


def _guarded(self, address):
    host = address[0] if isinstance(address, tuple) else None
    if host is not None and host not in ("127.0.0.1", "::1", "localhost"):
        raise OSError(f"external connection to {address!r}")
    return _connect(self, address)


socket.socket.connect = _guarded
"""


def test_fresh_install_triages_offline_in_under_60_seconds(tmp_path: Path) -> None:
    guard = tmp_path / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(GUARD)
    home = tmp_path / "home"
    home.mkdir()
    env = {
        "PATH": str(Path(sys.executable).parent),
        "HOME": str(home),
        "PYTHONPATH": str(guard),
    }
    if "SYSTEMROOT" in os.environ:  # Windows needs it to start Python
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]

    start = time.monotonic()
    init = subprocess.run(
        [
            sys.executable,
            "-m",
            "nuvaryn",
            "init",
            "demo",
            "--no-input",
            "--example",
            "github-triage",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert init.returncode == 0, init.stdout + init.stderr
    suite = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=tmp_path / "demo",
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    elapsed = time.monotonic() - start

    assert suite.returncode == 0, suite.stdout + suite.stderr
    assert "4 passed" in suite.stdout
    assert "external connection" not in suite.stdout + suite.stderr
    assert elapsed < 60, f"time to triage {elapsed:.1f} s"
