"""`nvrn config:show`: every effective value with its source, secrets redacted."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from nuvaryn.cli.main import app

TOML = '[budget]\ndaily_cap_usd = "5.00"\n\n[profile.prod.worker]\nrun_slots = 3\n'


def _project(tmp_path: Path, toml: str = TOML) -> str:
    path = tmp_path / "nuvaryn.toml"
    path.write_text(toml, encoding="utf-8")
    return str(path)


def test_every_key_with_layer_and_toml_location(tmp_path: Path) -> None:
    settings = _project(tmp_path)
    env = {"NUVARYN_PROFILE": "prod", "NUVARYN_PROVIDERS__OPENAI__API_KEY": "sk-secret"}
    result = CliRunner().invoke(app, ["--settings", settings, "--json", "config:show"], env=env)
    assert result.exit_code == 0, result.output
    rows = {r["key"]: r for r in json.loads(result.stdout)}
    assert rows["budget.daily_cap_usd"]["value"] == "5.00"
    assert rows["budget.daily_cap_usd"]["source"] == f"toml {settings}:2"
    assert rows["worker.run_slots"]["source"] == f"profile:prod {settings}:5"
    assert rows["worker.lease_s"]["source"] == "default"
    assert rows["providers.openai.api_key"]["value"] == "**********"
    assert rows["providers.openai.api_key"]["source"] == "env NUVARYN_PROVIDERS__OPENAI__API_KEY"
    assert "sk-secret" not in result.output


def test_text_output_lists_key_value_and_source(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["--settings", _project(tmp_path), "config:show"], env={})
    assert result.exit_code == 0, result.output
    line = next(ln for ln in result.stdout.splitlines() if ln.startswith("worker.lease_s"))
    assert "120" in line
    assert "default" in line


def test_invalid_settings_exit_3_with_all_errors(tmp_path: Path) -> None:
    toml = '[worker]\nrun_slots = "many"\nslots = 1\n'
    result = CliRunner().invoke(app, ["--settings", _project(tmp_path, toml), "config:show"])
    assert result.exit_code == 3
    for key in ("budget.daily_cap_usd", "worker.run_slots", "worker.slots"):
        assert key in result.output


def test_leaves_inside_a_json_env_value_name_that_variable(tmp_path: Path) -> None:
    env = {"NUVARYN_INGESTION__BOT_IDENTITIES": '{"github:main": ["nuvaryn-bot"]}'}
    args = ["--settings", _project(tmp_path), "--json", "config:show"]
    result = CliRunner().invoke(app, args, env=env)
    assert result.exit_code == 0, result.output
    rows = {r["key"]: r for r in json.loads(result.stdout)}
    row = rows["ingestion.bot_identities.github:main"]
    assert row["source"] == "env NUVARYN_INGESTION__BOT_IDENTITIES"
