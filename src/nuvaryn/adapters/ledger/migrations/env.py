"""Alembic env for the framework schema. Async engines for sqlite+aiosqlite and postgresql+asyncpg.

`upgrade_head` passes an open connection in `config.attributes["connection"]`. Without one (plain
`alembic` CLI against `sqlalchemy.url`) the env creates its own async engine.
"""

from __future__ import annotations

import asyncio

from alembic import context
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from nuvaryn.adapters.ledger.migrations import VERSION_TABLE
from nuvaryn.adapters.ledger.schema import metadata
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine

config = context.config


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=metadata,
        version_table=VERSION_TABLE,
        render_as_batch=connection.dialect.name == "sqlite",
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _engine(url: str) -> AsyncEngine:
    return create_sqlite_engine(url) if url.startswith("sqlite") else create_async_engine(url)


async def run_async_migrations(url: str) -> None:
    engine = _engine(url)
    async with engine.begin() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=metadata,
        version_table=VERSION_TABLE,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
elif (conn := config.attributes.get("connection")) is not None:
    do_run_migrations(conn)
else:
    url = config.get_main_option("sqlalchemy.url")
    if not url:
        raise RuntimeError("sqlalchemy.url is not configured")
    asyncio.run(run_async_migrations(url))
