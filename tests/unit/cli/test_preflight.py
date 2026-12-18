"""Preflight: unsupported Python and configured-but-missing extras exit 4."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nuvaryn.cli import preflight
from nuvaryn.cli.main import app

ANTHROPIC = (
    '[budget]\ndaily_cap_usd = "5"\n'
    '[models.roles.default]\nchain = [{ provider = "anthropic", model = "m" }]\n'
)
OFFLINE_ANTHROPIC = ANTHROPIC.replace("[models.roles", "[models]\noffline = true\n[models.roles")


@pytest.fixture(autouse=True)
def _anthropic_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NUVARYN_PROVIDERS__ANTHROPIC__API_KEY", "test-key")


def _installed_except(*missing: str) -> Callable[[str], bool]:
    return lambda name: name not in missing


def _settings(tmp_path: Path, toml: str) -> str:
    path = tmp_path / "nuvaryn.toml"
    path.write_text(toml, encoding="utf-8")
    return str(path)


def test_unsupported_python_exits_4_with_install_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(preflight, "python_version", lambda: (3, 11, 9))
    result = CliRunner().invoke(app, ["--settings", _settings(tmp_path, ANTHROPIC)])
    assert result.exit_code == 4
    assert "uv python install 3.12" in result.output


def test_missing_extra_exits_4_naming_the_extra(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(preflight, "module_available", _installed_except("anthropic"))
    result = CliRunner().invoke(app, ["--settings", _settings(tmp_path, ANTHROPIC)])
    assert result.exit_code == 4
    assert 'uv add "nuvaryn[anthropic]"' in result.output


def test_postgres_url_without_driver_exits_4(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    toml = '[budget]\ndaily_cap_usd = "5"\n[database]\nurl = "postgresql+asyncpg://u@h/db"\n'
    monkeypatch.setattr(preflight, "module_available", _installed_except("asyncpg"))
    result = CliRunner().invoke(app, ["--settings", _settings(tmp_path, toml)])
    assert result.exit_code == 4
    assert 'uv add "nuvaryn[postgres]"' in result.output


def test_installed_extras_pass(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(preflight, "module_available", _installed_except())
    result = CliRunner().invoke(app, ["--settings", _settings(tmp_path, ANTHROPIC)])
    assert result.exit_code == 0, result.output


def test_offline_settings_need_no_provider_extra(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # offline mode never builds a provider, so its extra is not needed
    monkeypatch.setattr(preflight, "module_available", _installed_except("anthropic"))
    result = CliRunner().invoke(app, ["--settings", _settings(tmp_path, OFFLINE_ANTHROPIC)])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    ("prefix", "command"),
    [
        ("/home/u/.local/share/uv/tools/nuvaryn", 'uv tool install "nuvaryn[anthropic,postgres]"'),
        ("/home/u/.cache/uv/archive-v0/AbC123", 'uvx --from "nuvaryn[anthropic,postgres]" nvrn'),
        ("/work/proj/.venv", 'uv add "nuvaryn[anthropic,postgres]"'),
        ("/usr", 'pip install "nuvaryn[anthropic,postgres]"'),
    ],
)
def test_install_command_matches_the_install_mode(
    tmp_path: Path, prefix: str, command: str
) -> None:
    project = Path(prefix).parent if prefix.endswith(".venv") else None
    assert (
        preflight.install_command(
            ["anthropic", "postgres"],
            prefix=Path(prefix),
            base_prefix=Path("/usr"),
            is_project=lambda p: p == project,
        )
        == command
    )


def test_missing_extra_is_reported_without_a_settings_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # env-only configuration still needs the extras it names
    monkeypatch.setenv("NUVARYN_BUDGET__DAILY_CAP_USD", "5")
    monkeypatch.setenv("NUVARYN_DATABASE__URL", "postgresql+asyncpg://u@h/db")
    monkeypatch.setattr(preflight, "module_available", _installed_except("asyncpg"))
    result = CliRunner().invoke(app, ["--settings", str(tmp_path / "nuvaryn.toml")])
    assert result.exit_code == 4
    assert "nuvaryn[postgres]" in result.output


def test_invalid_env_settings_without_a_file_do_not_block_the_preflight(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NUVARYN_WORKER__RUN_SLOTS", "many")
    result = CliRunner().invoke(app, ["--settings", str(tmp_path / "nuvaryn.toml")])
    assert result.exit_code == 0, result.output


def test_importing_nuvaryn_on_an_old_python_exits_4_before_any_new_syntax(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The guard runs before a module with 3.12-only syntax is even parsed."""
    import ast
    import runpy
    import sys

    import nuvaryn

    source = Path(nuvaryn.__file__).read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 8))  # the package entry parses on old interpreters
    monkeypatch.setattr(sys, "version_info", (3, 11, 9, "final", 0))
    with pytest.raises(SystemExit) as exited:
        runpy.run_path(nuvaryn.__file__)

    assert exited.value.code == 4
    err = capsys.readouterr().err
    assert "Python >= 3.12" in err
    assert "uv python install 3.12" in err
