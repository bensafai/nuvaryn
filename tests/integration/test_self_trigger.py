"""The github-triage example never triggers itself.

Across the example's own offline suite and a simulated 24-hour day, no run has a trigger event
authored by the bot. Each hour a person opens an issue and every third hour a person edits one.
Every approved plan writes labels and a comment to the fake GitHub, and each write comes back as
the webhook GitHub would send for it, signed and authored by the bot, including an
`issues.edited` the triage agent subscribes to.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from typer.testing import CliRunner

from nuvaryn.adapters.github.executors import GitHubCommentExecutor, GitHubLabelExecutor
from nuvaryn.adapters.github.read_client import read_clients
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.agents.registry import load_registry
from nuvaryn.api.app import create_app
from nuvaryn.cli.main import app
from nuvaryn.ingestion.dispatcher import work_item_rules
from nuvaryn.settings import load_settings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.github import FakeGitHub, FakeIssue
from nuvaryn.testing.runtime import Runtime, make_fake_model
from nuvaryn.testing.webhooks import signed_webhook_request

pytestmark = pytest.mark.self_trigger

BOT = "nuvaryn-bot"
REPO = {"name": "demo", "full_name": "octo/demo", "owner": {"login": "octo"}}
PLAN = {
    "conclusion": "triaged",
    "priority": "p2",
    "duplicates": [],
    "actions": [
        {"type": "github_labels", "params": {"repo": "octo/demo", "number": 1, "labels": ["bug"]}},
        {"type": "github_comment", "params": {"repo": "octo/demo", "number": 1, "body": "Thanks!"}},
    ],
}


def _no_lock(root: Path) -> None:
    return None


@pytest.fixture(scope="module")
def root(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    base = tmp_path_factory.mktemp("self_trigger")
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(base)
        mp.setattr("nuvaryn.cli.commands.init.lock", _no_lock)
        args = ["init", "demo", "--no-input", "--example", "github-triage"]
        result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    sys.path.insert(0, str(base / "demo"))
    try:
        yield base / "demo"
    finally:
        sys.path.remove(str(base / "demo"))
        for module in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
            del sys.modules[module]


@pytest.fixture
async def world(root: Path, tmp_path: Path) -> AsyncIterator[tuple[Runtime, FakeGitHub, Any]]:
    settings = load_settings(root, profile="test").settings.override(
        ingestion__sources={"github": {"github.com": {"secrets": ["test-secret"]}}},
        ingestion__bot_identities={"github:github.com": [BOT]},
        integrations__github={
            "github.com": {"read_token": "read-token", "write_token": "write-token"}
        },
    )
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{tmp_path / 'sim.db'}")
    await upgrade_head(engine)
    clock = ControllableClock()
    ledger = SqlLedger(engine, clock, work_item_rules=work_item_rules(settings))
    models = {
        role: make_fake_model(settings, role=role, call_tools=[], custom_output_args=PLAN)
        for role in settings.models.roles
    }
    runtime = Runtime(ledger, clock, settings, load_registry(settings), models)
    github = FakeGitHub(bot=BOT)
    github.repo("octo/demo", ["bug", "docs"], [FakeIssue(1, "First")])
    runtime.read_clients = dict(read_clients(settings, transport=github.transport))
    runtime.executors["triage"] = {
        "github_labels": GitHubLabelExecutor.from_settings(settings, transport=github.transport),
        "github_comment": GitHubCommentExecutor.from_settings(settings, transport=github.transport),
    }
    transport = httpx.ASGITransport(app=create_app(settings, ledger, clock))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:

        async def deliver(event: str, actor: str, number: int, **extra: Any) -> None:
            payload = {"sender": {"login": actor}, "repository": REPO} | extra
            payload["issue"] = {"number": number, "title": f"Issue {number}", "state": "open"}
            request = signed_webhook_request(settings.ingestion, "github", event, payload)
            assert (await client.post(**request)).status_code == 202

        try:
            yield runtime, github, deliver
        finally:
            await engine.dispose()


async def _count(runtime: Runtime, stmt: Any) -> int:
    async with runtime.ledger.engine.connect() as conn:
        return int((await conn.execute(stmt)).scalar_one())


async def test_a_simulated_day_has_no_self_triggered_run(
    world: tuple[Runtime, FakeGitHub, Any],
) -> None:
    runtime, github, deliver = world
    echoed = 0
    for hour in range(24):
        number = hour + 2
        github.issues["octo/demo"][number] = FakeIssue(number, f"Issue {number}")
        await deliver("issues.opened", "octocat", number)
        if hour % 3 == 0:
            await deliver("issues.edited", "octocat", number, changes={"title": {"from": "x"}})
        await runtime.drain()
        async with runtime.ledger.reader() as reader:
            pending = await reader.list_approvals(state="pending")
        for approval in pending:
            await runtime.decide(approval.id)
        await runtime.drain()
        writes = github.posts("labels") + github.posts("comments")
        for path, _ in writes[echoed:]:  # GitHub echoes every write as a webhook by the bot
            kind = "issues.labeled" if path.endswith("/labels") else "issue_comment.created"
            await deliver(kind, BOT, 1)
            await deliver("issues.edited", BOT, 1, changes={"body": {"from": "x"}})
        echoed = len(writes)
        await runtime.drain()
        await runtime.clock.advance(3600)

    bot_events = s.trigger_events.c.actor == BOT
    self_triggered = await _count(
        runtime,
        select(func.count()).select_from(s.run_inputs.join(s.trigger_events)).where(bot_events),
    )
    dropped = await _count(
        runtime,
        select(func.count())
        .select_from(s.trigger_events)
        .where(bot_events, s.trigger_events.c.state == "dropped_self_authored"),
    )
    all_bot = await _count(
        runtime, select(func.count()).select_from(s.trigger_events).where(bot_events)
    )
    runs = await _count(runtime, select(func.count()).select_from(s.runs))

    assert echoed > 0
    assert runs >= 24  # every person-opened issue was triaged
    assert self_triggered == 0
    assert dropped == all_bot == 2 * echoed


def test_the_examples_suite_has_no_self_triggered_run(root: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("NUVARYN_")}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-k", "bots_own"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert "2 passed" in done.stdout
