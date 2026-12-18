"""`nvrn init --trigger github|schedule`."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from nuvaryn.agents.contract import ScheduleTrigger, WebhookTrigger
from nuvaryn.cli.main import app

BASE = ["demo", "--db", "sqlite", "--provider", "openai", "--no-input"]


@pytest.fixture(autouse=True)
def fake_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    def lock(root: Path) -> None:
        (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    monkeypatch.setattr("nuvaryn.cli.commands.init.lock", lock)


def _init(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *triggers: str) -> Path:
    monkeypatch.chdir(tmp_path)
    flags = [arg for t in triggers for arg in ("--trigger", t)]
    result = CliRunner().invoke(app, ["init", *BASE, *flags])
    assert result.exit_code == 0, result.output
    return tmp_path / "demo"


def _contract_triggers(root: Path) -> list[dict[str, Any]]:
    code = (
        "import json, sys; sys.path.insert(0, '.');"
        "from app.agents.hello import contract;"
        "print(json.dumps([t.model_dump() for t in contract.triggers]))"
    )
    run = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-c", code], cwd=root, capture_output=True, text=True, check=True
    )
    return json.loads(run.stdout)


def _pytest(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def _env_entries(root: Path) -> list[str]:
    lines = (root / ".env.example").read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line and not line.startswith("#")]


def test_github_trigger_binds_hello_and_documents_the_webhook_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _init(tmp_path, monkeypatch, "manual", "github")

    triggers = _contract_triggers(root)
    assert {"kind": "manual"} in triggers
    webhooks = [WebhookTrigger.model_validate(t) for t in triggers if t["kind"] == "webhook"]
    assert [(w.source, w.event_types) for w in webhooks] == [("github", ["issues.opened"])]
    [secret] = [
        e for e in _env_entries(root) if e.startswith("NUVARYN_INGESTION__SOURCES__GITHUB=")
    ]
    value = json.loads(secret.partition("=")[2])
    assert re.fullmatch(r"<[^>]+>", value["github.com"]["secrets"][0])  # a placeholder only
    [bot] = [e for e in _env_entries(root) if e.startswith("NUVARYN_INGESTION__BOT_IDENTITIES=")]
    logins = json.loads(bot.partition("=")[2])["github:github.com"]
    assert re.fullmatch(r"<[^>]+>", logins[0])  # required under prod
    assert (root / "tests" / "test_github.py").is_file()
    assert not (root / "tests" / "test_schedule.py").exists()


def test_schedule_trigger_binds_hello_without_env_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _init(tmp_path, monkeypatch, "schedule")

    triggers = _contract_triggers(root)
    assert {"kind": "manual"} in triggers  # `nvrn dispatch hello` keeps working
    [schedule] = [ScheduleTrigger.model_validate(t) for t in triggers if t["kind"] == "schedule"]
    assert schedule.name == "daily"
    assert all("INGESTION" not in e for e in _env_entries(root))
    assert (root / "tests" / "test_schedule.py").is_file()


def test_every_trigger_generates_a_passing_offline_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _init(tmp_path, monkeypatch, "manual", "github", "schedule")

    run = _pytest(root)

    assert run.returncode == 0, run.stdout + run.stderr
    assert "3 passed" in run.stdout


def test_unknown_trigger_is_a_usage_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["init", *BASE, "--trigger", "gitlab"])

    assert result.exit_code == 2
    assert "gitlab" in result.stderr
