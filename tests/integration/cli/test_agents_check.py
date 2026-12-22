"""`nvrn agents:check [--schema]`."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from nuvaryn.agents.contract import contract_json_schema
from nuvaryn.cli.main import app


def _cli(root: Path, *args: str) -> tuple[int, str, str]:
    result = CliRunner().invoke(
        app, ["--settings", str(root / "nuvaryn.toml"), *args], env={"NUVARYN_PROFILE": "dev"}
    )
    return result.exit_code, result.stdout, result.stderr


def test_valid_enabled_contracts_pass(project: Path) -> None:
    code, out, err = _cli(project, "agents:check")
    assert code == 0, err
    assert "triage" in out


def test_invalid_contract_exits_1_with_every_issue(project: Path) -> None:
    toml = project / "nuvaryn.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8") + "[agents.triage.limits]\nmax_requests = 99\n",
        encoding="utf-8",
    )
    code, _, err = _cli(project, "agents:check")
    assert code == 1
    assert "NVR-A011" in err


def test_schema_prints_the_contract_json_schema(project: Path) -> None:
    code, out, _ = _cli(project, "agents:check", "--schema")
    assert code == 0
    assert json.loads(out) == contract_json_schema()


def test_a_configured_agent_is_checked_while_disabled(project: Path) -> None:
    toml = project / "nuvaryn.toml"
    text = toml.read_text(encoding="utf-8").replace('enabled = ["triage"]', "enabled = []")
    toml.write_text(text, encoding="utf-8")
    code, out, err = _cli(project, "agents:check")
    assert code == 0, err
    assert "triage: ok" in out

    toml.write_text(text + "[agents.triage.limits]\nmax_requests = 99\n", encoding="utf-8")
    code, _, err = _cli(project, "agents:check")
    assert code == 1
    assert "NVR-A011" in err
