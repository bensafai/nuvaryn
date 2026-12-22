"""`nvrn init` with the embedded database and manual trigger."""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from nuvaryn.cli.main import app

FLAGS = ["demo", "--db", "sqlite", "--provider", "openai", "--trigger", "manual", "--no-input"]
EXPECTED = {
    "pyproject.toml",
    "uv.lock",
    "nuvaryn.toml",
    ".env.example",
    ".gitignore",
    "README.md",
    ".github/workflows/ci.yml",
    "app/__init__.py",
    "app/agents/__init__.py",
    "app/agents/hello.py",
    "migrations/env.py",
    "migrations/script.py.mako",
    "tests/conftest.py",
    "tests/test_hello.py",
}


@pytest.fixture(autouse=True)
def fake_lock(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """`uv lock` needs the package index: replaced by a stub that records the call."""
    calls: list[Path] = []

    def lock(root: Path) -> None:
        calls.append(root)
        (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    monkeypatch.setattr("nuvaryn.cli.commands.init.lock", lock)
    return calls


def _init(
    cwd: Path, monkeypatch: pytest.MonkeyPatch, *args: str, answers: str | None = None
) -> Result:
    monkeypatch.chdir(cwd)
    return CliRunner().invoke(app, ["init", *args], input=answers)


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }


def test_flag_driven_and_interactive_modes_produce_identical_trees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "flags").mkdir()
    (tmp_path / "prompts").mkdir()

    by_flags = _init(tmp_path / "flags", monkeypatch, *FLAGS)
    by_prompts = _init(tmp_path / "prompts", monkeypatch, answers="demo\nsqlite\nopenai\nmanual\n")

    assert by_flags.exit_code == 0, by_flags.output
    assert by_prompts.exit_code == 0, by_prompts.output
    assert _tree(tmp_path / "flags" / "demo") == _tree(tmp_path / "prompts" / "demo")


def test_interactive_multi_choice_matches_repeated_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "flags").mkdir()
    (tmp_path / "prompts").mkdir()
    flags = ["demo", "--db", "sqlite", "--provider", "anthropic", "--provider", "openai"]
    flags += ["--trigger", "github", "--trigger", "schedule", "--no-input"]

    by_flags = _init(tmp_path / "flags", monkeypatch, *flags)
    by_prompts = _init(
        tmp_path / "prompts",
        monkeypatch,
        answers="demo\nsqlite\nanthropic, openai\ngithub,schedule\n",
    )

    assert by_flags.exit_code == 0, by_flags.output
    assert by_prompts.exit_code == 0, by_prompts.output
    assert _tree(tmp_path / "flags" / "demo") == _tree(tmp_path / "prompts" / "demo")


def test_interactive_choice_outside_the_options_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _init(tmp_path, monkeypatch, answers="demo\nsqlite\nopenai,nope\nmanual\n")

    assert result.exit_code == 2, result.output
    assert "'nope'" in result.output


def test_tree_holds_every_part_of_a_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_lock: list[Path]
) -> None:
    result = _init(tmp_path, monkeypatch, *FLAGS)
    root = tmp_path / "demo"

    assert result.exit_code == 0, result.output
    assert set(_tree(root)) >= EXPECTED
    assert fake_lock == [root]
    assert (root / "migrations" / "versions").is_dir()
    settings = tomllib.loads((root / "nuvaryn.toml").read_text(encoding="utf-8"))
    assert {"dev", "test", "prod"} <= set(settings["profile"])
    assert settings["agents"]["enabled"] == ["hello"]
    manifest = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert all("==" in dep for dep in manifest["project"]["dependencies"])
    assert "--nuvaryn-live" not in (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")


def test_env_template_holds_placeholders_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(tmp_path, monkeypatch, *FLAGS)
    lines = (tmp_path / "demo" / ".env.example").read_text(encoding="utf-8").splitlines()

    entries = [line for line in lines if line and not line.startswith("#")]
    assert entries
    assert all(re.fullmatch(r"NUVARYN_[A-Z0-9_]+=<[^>]+>", line) for line in entries), entries


def test_hello_world_agent_fits_in_forty_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(tmp_path, monkeypatch, *FLAGS)

    assert (
        len((tmp_path / "demo/app/agents/hello.py").read_text(encoding="utf-8").splitlines()) <= 40
    )


def test_generated_offline_test_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(tmp_path, monkeypatch, *FLAGS)

    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=tmp_path / "demo",
        capture_output=True,
        text=True,
        check=False,
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert "1 passed" in run.stdout


def test_non_empty_target_is_refused_with_its_conflicts_unless_forced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "demo"
    root.mkdir()
    (root / "README.md").write_text("mine\n", encoding="utf-8")
    (root / "notes.txt").write_text("mine\n", encoding="utf-8")

    refused = _init(tmp_path, monkeypatch, *FLAGS)
    assert refused.exit_code == 6
    assert "README.md" in refused.stderr
    assert "notes.txt" in refused.stderr
    assert not (root / "nuvaryn.toml").exists()

    forced = _init(tmp_path, monkeypatch, *FLAGS, "--force")
    assert forced.exit_code == 0, forced.output
    assert (root / "README.md").read_text(encoding="utf-8") != "mine\n"
    assert (root / "notes.txt").read_text(encoding="utf-8") == "mine\n"


def test_rerun_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init(tmp_path, monkeypatch, *FLAGS)
    before = _tree(tmp_path / "demo")

    again = _init(tmp_path, monkeypatch, *FLAGS)

    assert again.exit_code == 0, again.output
    assert _tree(tmp_path / "demo") == before


def test_init_inside_a_project_does_not_load_its_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "nuvaryn.toml").write_text("[budget]\ndaily_cap_usd = -1\n", encoding="utf-8")

    result = _init(tmp_path, monkeypatch, *FLAGS)  # init never reads the settings

    assert result.exit_code == 0, result.output
    assert (tmp_path / "demo" / "nuvaryn.toml").is_file()
