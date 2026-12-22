"""The production worker hands agents with an `embedding_role` a run-bound metered embedder, and
its calls are recorded as `call_records.kind = 'embedding'`."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Any

import anyio
import pytest
from sqlalchemy import select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.agents.registry import load_registry
from nuvaryn.runtime.roles import ledger_engine, serve_worker
from nuvaryn.settings import load_settings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.runtime import Runtime, make_fake_model

from .conftest import MODULE, TOML, run_cli

TOOL = """
agent = Agent(TestModel(), output_type=NotePlan)

@agent.tool
async def lookup(ctx, query: str) -> int:
    [vector] = await ctx.deps.embed([query], role="docs")
    return len(vector)
"""
EMBEDDING = """
[models.embedding_roles.docs]
chain = [{provider = "openai", model = "e"}]
[models.prices.openai.m]
input_per_mtok = "1"
output_per_mtok = "1"
[models.prices.openai.e]
input_per_mtok = "1"
output_per_mtok = "0"
"""


async def _call_records(project: Path) -> list[dict[str, Any]]:
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{project / 'var' / 'ledger.db'}")
    try:
        async with engine.connect() as conn:
            return [dict(m) for m in (await conn.execute(select(s.call_records))).mappings()]
    finally:
        await engine.dispose()


async def _embedding_calls(project: Path) -> list[dict[str, Any]]:
    return [r for r in await _call_records(project) if r["kind"] == "embedding"]


async def test_worker_meters_the_embedding_calls_of_an_agent(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUVARYN_WORKER__CLAIM_POLL_S", "0.05")
    monkeypatch.setenv("NUVARYN_DISPATCH__POLL_INTERVAL_S", "0.05")
    _use_embedder(project)
    settings = load_settings(project, profile="dev").settings
    assert run_cli(project, "dispatch", "triage")[0] == 0

    stop = anyio.Event()
    with anyio.fail_after(60):  # a loaded CI runner may take seconds to claim the run
        async with anyio.create_task_group() as tg:
            tg.start_soon(partial(serve_worker, stand_in=True), settings, project, stop)
            while not await _embedding_calls(project):  # noqa: ASYNC110 - polls another task's rows
                await anyio.sleep(0.05)
            stop.set()  # the run in flight ends within the grace period

    [call] = await _embedding_calls(project)
    assert (call["role"], call["provider"], call["model"]) == ("docs", "openai", "e")
    assert call["error"] is None


def _use_embedder(project: Path) -> None:
    """Give the project's agent an embedding role and a tool that embeds its query."""
    module = project / f"{MODULE}.py"
    source = module.read_text(encoding="utf-8")
    source = source.replace("agent = Agent(TestModel(), output_type=NotePlan)\n", TOOL)
    source = source.replace(
        "def make_deps(read_clients, settings):\n    return None",
        "def make_deps(read_clients, settings, *, embedder):\n    return embedder",
    )
    source = source.replace(
        '"model_role": "default",', '"model_role": "default", "embedding_role": "docs",'
    )
    module.write_text(source, encoding="utf-8")
    (project / "nuvaryn.toml").write_text(TOML + EMBEDDING, encoding="utf-8")


async def test_the_test_runtime_hands_the_agent_a_fake_embedder(project: Path) -> None:
    _use_embedder(project)
    settings = load_settings(project, profile="dev").settings
    clock = ControllableClock(1_800_000_000_000_000)
    engine = ledger_engine(settings, project)
    try:
        ledger = SqlLedger(engine, clock)
        models = {"default": make_fake_model(settings)}
        runtime = Runtime(ledger, clock, settings, load_registry(settings), models)
        await runtime.dispatch("triage")
        await runtime.drain()
        async with ledger.reader() as reader:
            [run] = await reader.list_runs()
    finally:
        await engine.dispose()

    assert (run.state, run.failure_reason) == ("proposed", None)
    assert await _embedding_calls(project)
