"""Every runtime process configures logging from settings first."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path

import anyio
import pytest

from nuvaryn.cli.main import app
from nuvaryn.runtime.logging import bind_run
from nuvaryn.settings.models import Settings

SECRET = "ghp-read-secret-123"  # noqa: S105 - test fixture value


@pytest.fixture(autouse=True)
def _restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers, root.level = handlers, level


def _settings(fmt: str) -> Settings:
    return Settings.model_validate(
        {
            "budget": {"daily_cap_usd": "5"},
            "logging": {"level": "INFO", "format": fmt},
            "integrations": {"github": {"github.com": {"read_token": SECRET}}},
        }
    )


def run_role(settings: Settings, root: Path) -> None:
    # the commands import the app module, so it loads first (as under the `nvrn` entry point)
    assert app is not None
    from nuvaryn.cli.commands.runtime import run_role as run

    run(_role, settings, root)


async def _role(settings: Settings, root: Path, stop: anyio.Event) -> None:
    with bind_run(run_id=42, trace_id="trace-42"):
        logging.getLogger("nuvaryn.test").info("token %s", SECRET)


def test_a_run_log_line_is_json_with_ids_and_the_secret_redacted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_role(_settings("json"), tmp_path)
    [line] = [x for x in capsys.readouterr().err.splitlines() if "nuvaryn.test" in x]
    entry = json.loads(line)
    assert (entry["run_id"], entry["trace_id"]) == (42, "trace-42")
    assert SECRET not in line
    assert entry["msg"] == "token **********"


def test_text_format_keeps_ids_and_redaction(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_role(_settings("text"), tmp_path)
    [line] = [x for x in capsys.readouterr().err.splitlines() if "nuvaryn.test" in x]
    assert "run_id=42" in line
    assert "trace_id=trace-42" in line
    assert SECRET not in line
