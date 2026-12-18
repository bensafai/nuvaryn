"""Settings-mapped command flags feed the `cli` settings layer."""

from __future__ import annotations

from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from nuvaryn.cli.commands import config, runtime
from nuvaryn.cli.main import CliState, app

TOML = '[budget]\ndaily_cap_usd = "5"\n[api]\nport = 8100\n'


def _project(tmp_path: Path) -> Path:
    path = tmp_path / "nuvaryn.toml"
    path.write_text(TOML, encoding="utf-8")
    return path


def test_serve_port_flag_overrides_the_project_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int] = []

    def fake_run_role(_role: object, settings: runtime.Settings, _root: Path) -> None:
        seen.append(settings.api.port)

    monkeypatch.setattr(runtime, "run_role", fake_run_role)
    settings = str(_project(tmp_path))
    result = CliRunner().invoke(app, ["--settings", settings, "serve", "--port", "9123"], env={})
    assert result.exit_code == 0, result.output
    assert seen == [9123]


def test_config_show_marks_a_flag_value_with_the_cli_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = CliState(profile=None, settings_file=_project(tmp_path), json=False)
    state.load({"api.port": 9123, "dev.reload": False})
    config.show(typer.Context(typer.main.get_command(app), obj=state))

    lines = capsys.readouterr().out.splitlines()
    assert "api.port = 9123  [cli]" in lines
    assert "dev.reload = false  [cli]" in lines
