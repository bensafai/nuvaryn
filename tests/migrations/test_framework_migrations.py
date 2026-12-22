"""Framework migrations on SQLite and PostgreSQL."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import (
    VERSION_TABLE,
    alembic_config,
    head_revision,
    upgrade_head,
)
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine

PG_URL = os.environ.get("NUVARYN_TEST_POSTGRES_URL")
PARTIAL_INDEXES = {"uq_runs_active_work_item", "ix_trigger_events_received", "ix_executions_retry"}


@pytest.fixture(params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)])
async def engine(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "sqlite":
        eng = create_sqlite_engine(f"sqlite+aiosqlite:///{tmp_path / 'm.db'}")
        yield eng
        await eng.dispose()
        return
    if not PG_URL:
        if os.environ.get("CI"):
            pytest.fail("NUVARYN_TEST_POSTGRES_URL is required in CI")
        pytest.skip("NUVARYN_TEST_POSTGRES_URL not set")
    schema_name = f"t_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(PG_URL)
    async with admin.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
    eng = create_async_engine(
        PG_URL, connect_args={"server_settings": {"search_path": schema_name}}
    )
    yield eng
    await eng.dispose()
    async with admin.begin() as conn:
        await conn.execute(text(f'DROP SCHEMA "{schema_name}" CASCADE'))
    await admin.dispose()


async def test_upgrade_from_empty_creates_every_table(engine: AsyncEngine) -> None:
    await upgrade_head(engine)
    async with engine.connect() as conn:
        tables = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
        query = text(f"SELECT version_num FROM {VERSION_TABLE}")  # noqa: S608 (constant name)
        version = (await conn.execute(query)).scalar()
    assert set(s.metadata.tables) <= tables
    assert "alembic_version" not in tables
    assert version == head_revision()


async def test_migrated_schema_matches_metadata(engine: AsyncEngine) -> None:
    await upgrade_head(engine)

    def diff(conn: Connection) -> list[object]:
        ctx = MigrationContext.configure(conn, opts={"compare_type": True})
        return [d for d in compare_metadata(ctx, s.metadata) if VERSION_TABLE not in str(d)]

    async with engine.connect() as conn:
        assert await conn.run_sync(diff) == []


async def test_upgrade_is_idempotent(engine: AsyncEngine) -> None:
    await upgrade_head(engine)
    await upgrade_head(engine)


async def test_partial_indexes_survive_batch_migration_on_sqlite(tmp_path: Path) -> None:
    eng = create_sqlite_engine(f"sqlite+aiosqlite:///{tmp_path / 'b.db'}")
    await upgrade_head(eng)

    def recreate(conn: Connection) -> None:
        ops = Operations(MigrationContext.configure(conn))
        for table in ("runs", "trigger_events", "executions"):
            with ops.batch_alter_table(table, recreate="always"):
                pass

    def partial_index_sql(conn: Connection) -> dict[str, str]:
        rows = conn.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'index'"))
        return {name: sql for name, sql in rows if name in PARTIAL_INDEXES}

    async with eng.begin() as conn:
        before = await conn.run_sync(partial_index_sql)
        await conn.run_sync(recreate)
        after = await conn.run_sync(partial_index_sql)
    await eng.dispose()

    assert set(before) == PARTIAL_INDEXES
    assert after == before
    assert all("WHERE" in sql for sql in after.values())


def test_a_percent_sign_in_the_script_path_or_url_is_kept(tmp_path: Path) -> None:
    cfg = alembic_config("sqlite:///a%20b.db", tmp_path / "a%b")

    assert cfg.get_main_option("script_location") == str(tmp_path / "a%b")
    assert cfg.get_main_option("sqlalchemy.url") == "sqlite:///a%20b.db"
