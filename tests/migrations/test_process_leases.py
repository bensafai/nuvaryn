"""Revision 0002 adds `process_leases` and changes no existing table."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Connection, inspect
from sqlalchemy.ext.asyncio import AsyncEngine

from nuvaryn.adapters.ledger.migrations import VERSION_TABLE, alembic_config
from nuvaryn.testing.databases import Database, database_url, engine_for


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
async def engine(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    database: Database = request.param
    async with database_url(request.config, database, tmp_path) as url:
        eng = engine_for(url)
        yield eng
        await eng.dispose()


def _upgrade_to(conn: Connection, revision: str) -> None:
    cfg = alembic_config()
    cfg.attributes["connection"] = conn
    command.upgrade(cfg, revision)


def _schema(conn: Connection) -> dict[str, dict[str, Any]]:
    insp = inspect(conn)
    return {
        table: {
            "columns": [
                (c["name"], str(c["type"]), c["nullable"]) for c in insp.get_columns(table)
            ],
            "pk": insp.get_pk_constraint(table)["constrained_columns"],
            "indexes": sorted(i["name"] or "" for i in insp.get_indexes(table)),
            "uniques": sorted(u["name"] or "" for u in insp.get_unique_constraints(table)),
            "fks": sorted(f["name"] or "" for f in insp.get_foreign_keys(table)),
        }
        for table in insp.get_table_names()
        if table != VERSION_TABLE
    }


async def test_0002_adds_process_leases_and_leaves_other_tables_alone(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(_upgrade_to, "0001")
        before = await conn.run_sync(_schema)
        await conn.run_sync(_upgrade_to, "0002")
    async with engine.connect() as conn:
        after = await conn.run_sync(_schema)

    leases = after.pop("process_leases")
    assert after == before
    assert leases["pk"] == ["name"]
    columns = {name: nullable for name, _, nullable in leases["columns"]}
    assert columns == {"name": False, "owner": True, "fencing_token": False, "expires_at": True}
