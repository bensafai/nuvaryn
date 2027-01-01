"""Revision 0003 adds `execution_resolutions` and copies the latest resolution of each execution."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Connection, inspect, select, text

from contract.ledger.seed import ORDER, ROWS
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import alembic_config, upgrade_head
from nuvaryn.testing.databases import Database, database_url, engine_for


def _to(conn: Connection, revision: str) -> None:
    cfg = alembic_config()
    cfg.attributes["connection"] = conn
    (command.downgrade if revision == "0002-" else command.upgrade)(cfg, revision.rstrip("-"))


@pytest.mark.parametrize(
    "database", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)]
)
async def test_0003_keeps_existing_resolutions_and_can_be_undone(
    request: pytest.FixtureRequest, tmp_path: Path, database: Database
) -> None:
    async with database_url(request.config, database, tmp_path) as url:
        engine = engine_for(url)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(_to, "0002")
                for name in ORDER[:-1]:  # all but execution_resolutions itself
                    await conn.execute(s.metadata.tables[name].insert().values(**ROWS[name]))
                await conn.execute(
                    text(
                        "UPDATE executions SET resolution = 'not_applied', "
                        "resolved_by = 'cli:ben', resolved_at = :at"
                    ),
                    {"at": ROWS["execution_attempts"]["started_at"] + 1},
                )
            await upgrade_head(engine)
            r = s.execution_resolutions
            async with engine.connect() as conn:
                rows = (
                    await conn.execute(select(r.c.attempt_no, r.c.resolution, r.c.decider))
                ).all()
            assert [tuple(row) for row in rows] == [(1, "not_applied", "cli:ben")]

            async with engine.begin() as conn:
                await conn.run_sync(_to, "0002-")
                tables = await conn.run_sync(lambda c: inspect(c).get_table_names())
            assert "execution_resolutions" not in tables
        finally:
            await engine.dispose()
