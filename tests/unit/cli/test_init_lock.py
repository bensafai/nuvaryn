"""`nvrn init` without a lockfile says so and how to create it."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from nuvaryn.cli.commands import init


def _which(found: str | None) -> Callable[[str], str | None]:
    return lambda _name: found


def test_without_uv_init_names_the_missing_lockfile_and_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(init.shutil, "which", _which(None))
    init.lock(tmp_path)
    err = capsys.readouterr().err
    assert "uv.lock is missing" in err
    assert f"cd {tmp_path} && uv lock" in err


def test_a_failed_uv_lock_names_the_missing_lockfile_and_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failed(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, "", "no network")

    monkeypatch.setattr(init.shutil, "which", _which("/bin/uv"))
    monkeypatch.setattr(init.subprocess, "run", failed)
    init.lock(tmp_path)
    err = capsys.readouterr().err
    assert "uv.lock is missing" in err
    assert f"cd {tmp_path} && uv lock" in err
    assert "no network" in err
