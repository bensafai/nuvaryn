"""Content pruning by the retention job and `nvrn ledger:prune`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import select, update

from integration.cli.test_runs import PLAN, _flow, runtime  # noqa: F401  # pyright: ignore[reportPrivateUsage, reportUnusedImport]
from integration.conftest import project, run_cli  # noqa: F401  # pyright: ignore[reportUnusedImport]
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.orchestration.domain.retention import DAY_US
from nuvaryn.orchestration.housekeeping import prune
from nuvaryn.orchestration.ports import PruneCounts
from nuvaryn.testing.runtime import Runtime, make_fake_model


async def _content(rt: Runtime) -> dict[str, list[dict[str, Any]]]:
    tables = {
        "events": select(
            s.trigger_events.c.id, s.trigger_events.c.payload, s.trigger_events.c.content_pruned_at
        ),
        "transcripts": select(
            s.run_transcripts.c.run_id,
            s.run_transcripts.c.messages,
            s.run_transcripts.c.content_pruned_at,
        ),
        "plans": select(
            s.plans.c.run_id, s.plans.c.content, s.plans.c.conclusion, s.plans.c.content_pruned_at
        ),
    }
    async with rt.ledger.engine.connect() as conn:
        return {k: [dict(r) for r in (await conn.execute(q)).mappings()] for k, q in tables.items()}


async def _pending(rt: Runtime) -> int:
    """Run c: proposed with its approval still pending. Its run id."""
    rt.models["default"] = make_fake_model(rt.settings, custom_output_args=PLAN)
    await rt.dispatch("triage", {"key": "c"})
    await rt.drain()
    async with rt.ledger.reader() as reader:
        [approval] = await reader.list_approvals(state="pending")
    return approval.run_id


async def test_retention_clears_old_content_keeps_held_plans_and_is_idempotent(
    runtime: Runtime,  # noqa: F811
) -> None:
    done, failed = await _flow(runtime)
    held = await _pending(runtime)

    assert await prune(runtime.ledger, runtime.clock.now(), days=30) == PruneCounts()
    now = runtime.clock.now() + 31 * DAY_US
    async with runtime.ledger.engine.begin() as conn:  # a long expiry: still open to a decision
        await conn.execute(
            update(s.approvals)
            .where(s.approvals.c.state == "pending")
            .values(expires_at=now + 2 * DAY_US)
        )
    counts = await prune(runtime.ledger, now, days=30)

    assert (counts.events, counts.plans) == (3, 1)
    assert counts.transcripts >= 3
    db = await _content(runtime)
    assert all((e["payload"], e["content_pruned_at"]) == (None, now) for e in db["events"])
    assert all(t["messages"] is None for t in db["transcripts"])
    by_run = {p["run_id"]: p for p in db["plans"]}
    assert (by_run[done]["content"], by_run[done]["conclusion"]) == (None, None)
    assert by_run[done]["content_pruned_at"] == now
    assert by_run[held]["content"] is not None
    assert by_run[held]["content_pruned_at"] is None
    assert failed not in by_run
    assert await prune(runtime.ledger, now + DAY_US, days=30) == PruneCounts()

    # past its expiry nobody can approve it, although no sweep has marked it
    assert await prune(runtime.ledger, now + 2 * DAY_US, days=30) == PruneCounts(plans=1)
    [plan] = [p for p in (await _content(runtime))["plans"] if p["run_id"] == held]
    assert plan["content"] is None


async def test_ledger_prune_cli_dry_run_changes_nothing(
    runtime: Runtime,  # noqa: F811
    project: Path,  # noqa: F811
) -> None:
    await _flow(runtime)  # the controllable clock starts at 0: decades past retention
    before = await _content(runtime)

    code, out, err = run_cli(project, "--json", "ledger:prune", "--dry-run")
    assert code == 0, err
    counts = json.loads(out)
    assert counts["events"] == 2
    assert counts["plans"] == 1
    assert await _content(runtime) == before

    code, out, err = run_cli(project, "ledger:prune")
    assert code == 0, err
    assert "pruned: 2 events" in out
    assert all(e["payload"] is None for e in (await _content(runtime))["events"])
