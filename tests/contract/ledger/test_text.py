"""Text the database cannot hold is replaced on the way in, on every ledger backend."""

from __future__ import annotations

from sqlalchemy import insert, select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger, SqlLedgerReader

from .seed import ROWS, seed_all

BAD = "a\x00b\ud83d"


async def test_nul_and_unpaired_surrogates_are_replaced_in_every_text_column(
    ledger: SqlLedger,
) -> None:
    async with ledger.transaction() as session:
        await seed_all(session.connection)
        await session.connection.execute(s.plans.update().values(conclusion=BAD))
        attempt = ROWS["execution_attempts"] | {"id": 2, "attempt_no": 2}
        await session.connection.execute(insert(s.execution_attempts).values(**attempt))
        receipt = {"id": 2, "attempt_id": 2, "status": "permanent_failure", "recorded_at": 1}
        await session.connection.execute(
            insert(s.execution_receipts).values(**receipt, error=BAD, external_ref=BAD)
        )

    async with ledger.reader() as reader:
        detail = await reader.get_run_detail(1)
    assert detail.plan is not None
    assert detail.plan.conclusion == "a?b?"
    stored = detail.executions[0].attempts[1].receipt
    assert stored is not None
    assert (stored.error, stored.external_ref) == ("a?b?", "a?b?")


async def test_a_filter_with_such_text_finds_nothing_instead_of_failing(ledger: SqlLedger) -> None:
    async with ledger.reader() as reader:
        assert isinstance(reader, SqlLedgerReader)
        assert await reader.list_runs(agent=BAD) == []


async def test_unset_text_stays_null(ledger: SqlLedger) -> None:
    async with ledger.transaction() as session:
        await seed_all(session.connection)
        found = await session.connection.execute(select(s.runs.c.failure_reason))
    assert found.scalar_one() is None
