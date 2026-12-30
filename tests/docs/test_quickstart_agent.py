"""The quickstart chapter "Your own agent", followed literally in a fresh project.

Commands and settings come from the page itself, so a step that is missing or wrong there fails
here. The one step the page describes in prose, replacing the `pytest.fail` lines, is done with a
minimal assertion.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nuvaryn.cli.main import app

QUICKSTART = Path(__file__).resolve().parents[2] / "docs" / "quickstart.md"
FENCE = re.compile(r"^```(\w+)\n(.*?)^```", re.MULTILINE | re.DOTALL)
MODULES = {"nvrn": "nuvaryn", "pytest": "pytest"}


def _no_lock(root: Path) -> None:
    """`uv lock` would need the network."""


def _run(line: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run a `uv run <tool> ...` line of the page with this interpreter instead of uv."""
    uv, run, tool, *args = shlex.split(line)
    assert (uv, run) == ("uv", "run"), line
    env = {k: v for k, v in os.environ.items() if not k.startswith("NUVARYN_")}
    return subprocess.run(  # noqa: S603  # the commands of our own page
        [sys.executable, "-m", MODULES[tool], *args],
        cwd=cwd,
        env=env | {"NUVARYN_PROFILE": "test"},  # set in chapter 4
        capture_output=True,
        text=True,
        check=False,
    )


def test_own_agent_chapter_ends_in_a_passing_offline_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("openai")  # agents:check resolves the provider of the default role
    page = QUICKSTART.read_text(encoding="utf-8")
    chapter = page.split("## 7. Your own agent\n")[1].split("\n## ")[0]
    (_, create), (_, settings), (_, verify) = FENCE.findall(chapter)
    make_agent, first_test = create.splitlines()
    enabled, table = settings.removeprefix("[agents]\n").split("\n", 1)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("nuvaryn.cli.commands.init.lock", _no_lock)
    created = CliRunner().invoke(app, ["init", "hello", "--no-input"])
    assert created.exit_code == 0, created.output
    root = tmp_path / "hello"
    made = _run(make_agent, root)
    assert made.returncode == 0, made.stderr
    stubs = _run(first_test, root)
    assert stubs.returncode == 1, stubs.stdout + stubs.stderr  # "fails until you fill in"

    toml = root / "nuvaryn.toml"
    before = toml.read_text(encoding="utf-8")
    assert before.count('enabled = ["hello"]') == 1
    after = before.replace('enabled = ["hello"]', enabled)
    toml.write_text(f"{after}\n{table}", encoding="utf-8")
    test_file = root / first_test.split()[-1]
    filled = re.sub(
        r"pytest\.fail\(.*\)", "assert result.output.actions", test_file.read_text(encoding="utf-8")
    )
    test_file.write_text(filled, encoding="utf-8")

    for line in verify.splitlines():
        done = _run(line, root)
        assert done.returncode == 0, line + done.stdout + done.stderr
        if "agents:check" in line:
            assert done.stdout.splitlines() == ["hello: ok", "triage: ok"]
