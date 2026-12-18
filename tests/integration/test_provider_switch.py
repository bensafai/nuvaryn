"""Switching the triage role to another provider changes only settings.

The same project runs twice: once with the role on one provider, once with a two-provider fallback
chain. Between the runs only `nuvaryn.toml` changes, and the call records follow the settings.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from integration.conftest import project  # noqa: F401  # pyright: ignore[reportUnusedImport]
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import MockExecutor
from nuvaryn.agents.registry import load_registry
from nuvaryn.ingestion.dispatcher import work_item_rules
from nuvaryn.runtime.roles import ledger_engine
from nuvaryn.settings import load_settings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.runtime import Runtime, make_fake_model

PLAN: dict[str, Any] = {"conclusion": "c", "actions": [{"type": "note", "params": {"text": "x"}}]}
OPENAI = 'chain = [{provider = "openai", model = "m"}]'
SWITCHED = (
    'chain = [{provider = "anthropic", model = "a-1"},'
    ' {provider = "openai_compatible", model = "q-1", base_url = "http://localhost:8000/v1",'
    " max_output_tokens = 1000}]"
)


def _code_digest(root: Path) -> dict[str, str]:
    """Every project file except the settings file and runtime state."""
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
        and p.name != "nuvaryn.toml"
        and not {"var", "__pycache__"} & set(p.relative_to(root).parts)
    }


async def _calls(root: Path, clock: ControllableClock) -> list[tuple[int, str, str]]:
    settings = load_settings(root, profile="dev").settings
    engine = ledger_engine(settings, root)
    try:
        ledger = SqlLedger(engine, clock, work_item_rules=work_item_rules(settings))
        models = {"default": make_fake_model(settings, custom_output_args=PLAN)}
        rt = Runtime(ledger, clock, settings, load_registry(settings), models)
        rt.executors["triage"]["note"] = MockExecutor("note")
        await rt.dispatch("triage")
        await rt.drain()
        async with ledger.reader() as reader:
            [run, *_] = await reader.list_runs(agent="triage")
            detail = await reader.get_run_detail(run.id)
        assert run.state == "proposed"
        return [(c.chain_index, c.provider, c.model) for c in detail.calls]
    finally:
        await engine.dispose()


async def test_switching_the_provider_changes_only_settings(project: Path) -> None:  # noqa: F811
    toml = project / "nuvaryn.toml"
    clock = ControllableClock()
    before = _code_digest(project)

    assert await _calls(project, clock) == [(0, "openai", "m")]

    toml.write_text(toml.read_text(encoding="utf-8").replace(OPENAI, SWITCHED), encoding="utf-8")
    await clock.advance(2 * 86_400)  # past the cooldown and into a new budget day

    # The first entry answers, so the fallback entry is configured but never called.
    assert await _calls(project, clock) == [(0, "anthropic", "a-1")]
    assert _code_digest(project) == before
