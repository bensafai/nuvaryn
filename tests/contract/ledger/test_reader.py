"""Ledger reader and migration status over the seeded ledger."""

from __future__ import annotations

import pytest

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import head_revision, pending_revisions
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.types import NotFound

from .seed import seed_all


async def test_reader_lists_seeded_rows(ledger: SqlLedger) -> None:
    async with ledger.engine.begin() as conn:
        await seed_all(conn)
        await conn.execute(
            s.run_state_history.insert().values(
                id=2, run_id=1, from_state="queued", to_state="running", actor="worker:1", at=2
            )
        )

    async with ledger.reader() as r:
        assert [run.id for run in await r.list_runs(state="running")] == [1]
        assert await r.list_runs(agent="other") == []
        assert [run.id for run in await r.list_runs(work_key="hello:manual/1")] == [1]
        assert await r.list_runs(work_key="hello:manual/2") == []
        detail = await r.get_run_detail(1)
        assert [h.to_state for h in detail.history] == ["queued", "running"]
        assert [e.id for e in detail.inputs] == [1]
        approval = await r.get_approval(1)
        assert (approval.plan_hash, approval.run_id, approval.agent_name) == (
            "sha256:p",
            1,
            "hello",
        )
        assert [a.id for a in await r.list_approvals(state="approved")] == [1]
        assert [e.state for e in await r.list_events()] == ["received"]
        assert [x.idempotency_key for x in await r.list_executions(approval_id=1)] == ["k" * 32]
        with pytest.raises(NotFound):
            await r.get_run_detail(99)
        with pytest.raises(NotFound):
            await r.get_approval(99)


async def test_pending_migrations(ledger: SqlLedger, tmp_path: object) -> None:
    assert await ledger.pending_migrations() == []
    assert ledger.dialect in {"sqlite", "postgresql"}
    fresh = create_sqlite_engine(f"sqlite+aiosqlite:///{tmp_path}/fresh.db")
    try:
        assert (await pending_revisions(fresh))[-1] == head_revision()
    finally:
        await fresh.dispose()
