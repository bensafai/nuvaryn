"""`nvrn init` database, provider and trigger choices generate valid projects.

Each generated project passes `nvrn agents:check` and its offline test suite in the test profile.
The check runs in process with the provider extras reported installed (CI has none of them), and
forgets the project's `app` package afterwards so projects never share it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from typer.testing import CliRunner

from nuvaryn.cli import preflight
from nuvaryn.cli.main import app
from nuvaryn.settings import load_settings


def _installed(name: str) -> bool:
    return True


@pytest.fixture(autouse=True)
def fake_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    def lock(root: Path) -> None:
        (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    monkeypatch.setattr("nuvaryn.cli.commands.init.lock", lock)
    monkeypatch.setattr(preflight, "module_available", _installed)


def _init(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *args: str) -> Path:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["init", "demo", "--no-input", *args])
    assert result.exit_code == 0, result.output
    return tmp_path / "demo"


def _agents_check(root: Path) -> tuple[int, str]:
    settings = str(root / "nuvaryn.toml")
    try:
        result = CliRunner().invoke(
            app, ["--settings", settings, "agents:check"], env={"NUVARYN_PROFILE": "test"}
        )
    finally:
        if str(root) in sys.path:
            sys.path.remove(str(root))
        for module in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
            del sys.modules[module]
    return result.exit_code, result.output


def _assert_valid(root: Path) -> None:
    code, output = _agents_check(root)
    assert code == 0, output
    assert "hello: ok" in output
    env = {k: v for k, v in os.environ.items() if not k.startswith("NUVARYN_")}
    tests = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert tests.returncode == 0, tests.stdout + tests.stderr


def _env_names(root: Path) -> dict[str, str]:
    lines = (root / ".env.example").read_text(encoding="utf-8").splitlines()
    pairs = [line.partition("=") for line in lines if line and not line.startswith("#")]
    return {name: value for name, _, value in pairs}


def _extras(root: Path) -> set[str]:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    [dependency] = project["project"]["dependencies"]
    return set(dependency.partition("[")[2].partition("]")[0].split(","))


def test_postgres_database_has_no_password_in_the_url_and_a_placeholder_in_the_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _init(tmp_path, monkeypatch, "--db", "postgres", "--provider", "openai")

    settings = load_settings(root, profile="test").settings
    url = urlsplit(settings.database.url)
    assert url.scheme == "postgresql+asyncpg"
    assert url.password is None
    assert _env_names(root)["NUVARYN_DATABASE__PASSWORD"].startswith("<")
    assert "postgres" in _extras(root)
    _assert_valid(root)


def test_sqlite_database_needs_no_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _init(tmp_path, monkeypatch, "--db", "sqlite", "--provider", "openai")

    assert load_settings(root, profile="test").settings.database.url.startswith("sqlite")
    assert "NUVARYN_DATABASE__PASSWORD" not in _env_names(root)
    assert "postgres" not in _extras(root)


@pytest.mark.parametrize(
    ("provider", "extra", "key"),
    [
        ("openai", "openai", "NUVARYN_PROVIDERS__OPENAI__API_KEY"),
        ("anthropic", "anthropic", "NUVARYN_PROVIDERS__ANTHROPIC__API_KEY"),
        ("google", "google", "NUVARYN_PROVIDERS__GOOGLE__API_KEY"),
        ("openai_compatible", "openai", None),
    ],
)
def test_each_provider_generates_a_valid_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, extra: str, key: str | None
) -> None:
    root = _init(tmp_path, monkeypatch, "--provider", provider)

    settings = load_settings(root, profile="test").settings
    [entry] = settings.models.roles["default"].chain
    assert entry.provider == provider
    assert (entry.base_url is not None) == (provider == "openai_compatible")
    assert extra in _extras(root)
    keys = {n for n in _env_names(root) if n.endswith("__API_KEY")}
    assert keys == ({key} if key else set())
    _assert_valid(root)


def test_several_providers_document_every_key_and_install_every_extra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _init(tmp_path, monkeypatch, "--provider", "anthropic", "--provider", "google")

    keys = {n for n in _env_names(root) if n.endswith("__API_KEY")}
    assert keys == {"NUVARYN_PROVIDERS__ANTHROPIC__API_KEY", "NUVARYN_PROVIDERS__GOOGLE__API_KEY"}
    assert {"anthropic", "google"} <= _extras(root)
    assert load_settings(root, profile="test").settings.models.roles["default"].chain[
        0
    ].provider == ("anthropic")


def test_unknown_database_is_a_usage_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["init", "demo", "--no-input", "--db", "mysql"])

    assert result.exit_code == 2
    assert "mysql" in result.stderr


@pytest.mark.parametrize(
    "triggers", [(), ("github",), ("schedule",), ("github", "schedule")], ids=str
)
def test_every_trigger_combination_generates_a_valid_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, triggers: tuple[str, ...]
) -> None:
    flags = [arg for t in ("manual", *triggers) for arg in ("--trigger", t)]
    root = _init(tmp_path, monkeypatch, "--db", "postgres", *flags)

    _assert_valid(root)
