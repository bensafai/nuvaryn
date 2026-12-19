"""`nvrn init` without a lockfile says so and how to create it, and fails if `uv lock` failed."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from nuvaryn.cli.commands import init
from nuvaryn.cli.main import app


def _which(found: str | None) -> Callable[[str], str | None]:
    return lambda _name: found


def test_without_uv_init_names_the_missing_lockfile_and_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(init.shutil, "which", _which(None))
    init.lock(tmp_path)  # no exit: without uv the project still runs on the current Python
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
    with pytest.raises(typer.Exit) as exc:
        init.lock(tmp_path)
    assert exc.value.exit_code == 1
    err = capsys.readouterr().err
    assert "uv.lock is missing" in err
    assert f"cd {tmp_path} && uv lock" in err
    assert "no network" in err


def test_init_lists_the_files_then_fails_without_a_next_step_when_uv_lock_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failed(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, "", "no network")

    monkeypatch.setattr(init.shutil, "which", _which("/bin/uv"))
    monkeypatch.setattr(init.subprocess, "run", failed)
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["init", "demo", "--no-input"])
    assert result.exit_code == 1
    assert "created pyproject.toml" in result.stdout  # the project exists, only the lock is missing
    assert "no network" in result.stderr
    assert "next:" not in result.stderr
