"""Shared integration fixtures: a project with one enabled manual agent."""

from __future__ import annotations

import sys
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nuvaryn.cli.main import app

MODULE = "nvrn_dispatch_sample"
SOURCE = """
from typing import Literal
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from nuvaryn import AgentContract, Plan

class Note(BaseModel):
    text: str

class NoteAction(BaseModel):
    type: Literal["note"]
    params: Note

class NotePlan(Plan):
    actions: list[NoteAction]

agent = Agent(TestModel(), output_type=NotePlan)

class NoteExecutor:
    async def check_preconditions(self, params, ctx): ...
    async def send(self, params, ctx): ...

def make_deps(read_clients, settings):
    return None

contract = AgentContract.model_validate({
    "schema_version": 1, "name": "triage", "version": "1",
    "agent": f"{__name__}:agent", "plan_schema": f"{__name__}:NotePlan",
    "deps_factory": f"{__name__}:make_deps", "model_role": "default",
    "triggers": [{"kind": "manual"}], "work_key": "triage:{source_instance}",
    "limits": {
        "max_requests": 5, "max_tool_calls": 10, "max_input_tokens": 20000,
        "max_output_tokens": 4000, "max_output_tokens_per_request": 1000,
        "max_wall_time_s": 120, "worst_case_usd": "0.50",
    },
    "actions": [{"type": "note", "params_schema": f"{__name__}:Note",
                 "executor": f"{__name__}:NoteExecutor"}],
    "approval": "required", "reads": [],
})
"""
TOML = f"""
[budget]
daily_cap_usd = "5"
[database]
url = "sqlite+aiosqlite:///./var/ledger.db"
[models]
offline = true
[models.roles.default]
chain = [{{provider = "openai", model = "m"}}]
[agents]
enabled = ["triage"]
[agents.triage]
contract = "{MODULE}:contract"
"""


def _available(module: str) -> bool:
    return True


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Path]:
    # The settings name a provider role for NVR-A008. Dispatch never calls it, so no extra.
    monkeypatch.setattr("nuvaryn.cli.preflight.module_available", _available)
    (tmp_path / f"{MODULE}.py").write_text(SOURCE, encoding="utf-8")
    (tmp_path / "nuvaryn.toml").write_text(TOML, encoding="utf-8")
    sys.path.insert(0, str(tmp_path))
    try:
        assert run_cli(tmp_path, "migrate")[0] == 0
        yield tmp_path
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop(MODULE, None)


def run_cli(root: Path, *args: str) -> tuple[int, str, str]:
    # Own thread: commands call anyio.run, which refuses a thread with a running event loop.
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(
            CliRunner().invoke,
            app,
            ["--settings", str(root / "nuvaryn.toml"), *args],
            env={"NUVARYN_PROFILE": "dev"},
        ).result()
    return result.exit_code, result.stdout, result.stderr


def declare_reconcilable_and_disable(project: Path) -> None:
    """The note action becomes `reconcilable`, and the agent is configured but not enabled."""
    module, toml = project / f"{MODULE}.py", project / "nuvaryn.toml"
    source = SOURCE.replace(
        '{"type": "note",', '{"type": "note", "effect_class": "reconcilable",'
    ).replace(
        "    async def send(self, params, ctx): ...",
        "    async def send(self, params, ctx): ...\n"
        "    async def reconcile(self, params, ctx): ...",
    )
    assert source.count("reconcil") == 2
    module.write_text(source, encoding="utf-8")
    toml.write_text(TOML.replace('enabled = ["triage"]', "enabled = []"), encoding="utf-8")
    sys.modules.pop(MODULE, None)
