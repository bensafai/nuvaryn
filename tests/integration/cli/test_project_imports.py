"""The `nvrn` console script imports project agents from the project root.

A console script puts its own bin directory on `sys.path`, not the working directory, so a
project's `app.agents...` contract paths resolve only if nvrn adds the project root itself.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nuvaryn.cli.main import app

NVRN = Path(sys.executable).parent / "nvrn"


def _no_lock(root: Path) -> None:
    return None


@pytest.mark.skipif(
    sys.platform == "win32", reason="SIGINT stop; the Windows stop is test_windows_shutdown"
)
def test_worker_imports_project_agents_without_pythonpath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("nuvaryn.cli.commands.init.lock", _no_lock)
    args = ["init", "demo", "--no-input"]
    assert CliRunner().invoke(app, args).exit_code == 0
    root = tmp_path / "demo"
    env = {k: v for k, v in os.environ.items() if not k.startswith("NUVARYN_")}
    env.pop("PYTHONPATH", None)
    env["NUVARYN_PROFILE"] = "test"

    def nvrn(*argv: str) -> subprocess.Popen[str]:
        return subprocess.Popen(  # noqa: S603 (fixed argv)
            [str(NVRN), *argv], cwd=root, env=env, text=True, stderr=subprocess.PIPE
        )

    assert nvrn("migrate").wait(timeout=60) == 0
    worker = nvrn("worker")
    try:
        with pytest.raises(subprocess.TimeoutExpired):  # a registry error exits at once
            worker.wait(timeout=5)
        worker.send_signal(signal.SIGINT)
        _, err = worker.communicate(timeout=30)
    finally:
        worker.kill()
    assert worker.returncode == 0, err
    assert "NVR-A001" not in err
