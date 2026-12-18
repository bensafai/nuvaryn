"""`nvrn simulate FIXTURE [--real-models]`."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nuvaryn.cli.main import app

MODULE = "nvrn_dispatch_sample"  # written by the `project` fixture

MANUAL = '"triggers": [{"kind": "manual"}], "work_key": "triage:{source_instance}"'
WEBHOOK = (
    '"triggers": [{"kind": "webhook", "source": "github", "event_types": ["issues.opened"]}],'
    ' "work_key": "triage:{host}/{owner}/{repo}#{number}"'
)
RECORDED = {
    "source": "github",
    "instance": "github.com",
    "event": "issues",
    "payload": {
        "action": "opened",
        "sender": {"login": "octocat"},
        "repository": {"name": "r", "owner": {"login": "o"}},
        "issue": {"number": 7, "title": "Crash on start"},
    },
}


@pytest.fixture
def fixture_file(project: Path) -> Path:
    module = project / f"{MODULE}.py"
    source = module.read_text(encoding="utf-8")
    assert MANUAL in source
    module.write_text(source.replace(MANUAL, WEBHOOK), encoding="utf-8")
    sys.modules.pop(MODULE, None)
    path = project / "issues_opened.json"
    path.write_text(json.dumps(RECORDED), encoding="utf-8")
    return path


def run_cli(root: Path, *args: str) -> tuple[int, str, str]:
    result = CliRunner().invoke(
        app, ["--settings", str(root / "nuvaryn.toml"), *args], env={"NUVARYN_PROFILE": "dev"}
    )
    return result.exit_code, result.stdout, result.stderr


def _project_events(project: Path) -> int:
    with sqlite3.connect(project / "var" / "ledger.db") as conn:
        return conn.execute("SELECT count(*) FROM trigger_events").fetchone()[0]


def test_replays_a_recorded_webhook_end_to_end_with_fake_models(
    project: Path, fixture_file: Path
) -> None:
    code, out, err = run_cli(project, "--json", "simulate", str(fixture_file))

    assert code == 0, err
    result = json.loads(out)
    assert result["event"]["state"] == "dispatched"
    assert [(r["agent"], r["work_key"], r["state"]) for r in result["runs"]] == [
        ("triage", "triage:github.com/o/r#7", "proposed")
    ]
    assert [a["state"] for a in result["approvals"]] == ["pending"]
    assert _project_events(project) == 0  # a temporary ledger, never the project's


def test_human_output_names_the_event_outcome_and_the_run(
    project: Path, fixture_file: Path
) -> None:
    code, out, err = run_cli(project, "simulate", str(fixture_file))

    assert code == 0, err
    assert "dispatched" in out
    assert "proposed" in out


def test_real_models_are_refused_under_the_test_profile(project: Path, fixture_file: Path) -> None:
    code, _, err = run_cli(
        project, "--profile", "test", "simulate", str(fixture_file), "--real-models"
    )

    assert code == 2
    assert "--real-models" in err


def test_unreadable_fixture_is_a_usage_error(project: Path) -> None:
    code, _, err = run_cli(project, "simulate", str(project / "missing.json"))

    assert code == 2
    assert "missing.json" in err
