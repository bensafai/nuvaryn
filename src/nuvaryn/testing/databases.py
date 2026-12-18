"""Test databases: a SQLite file or a throwaway database on a PostgreSQL server.

`--nuvaryn-db=sqlite` runs only the SQLite cases, `--nuvaryn-db=<postgresql URL>` only the
PostgreSQL cases against that server. Without the option both run, PostgreSQL through
`NUVARYN_TEST_POSTGRES_URL`, skipped when it is unset and required when `CI` is set.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import pytest
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from nuvaryn.adapters.ledger.postgres import create_postgres_engine
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine

DB_OPTION = "--nuvaryn-db"
POSTGRES_ENV = "NUVARYN_TEST_POSTGRES_URL"
Database = Literal["sqlite", "postgres"]


def add_option(parser: pytest.Parser) -> None:
    parser.addoption(
        DB_OPTION,
        default=None,
        help="'sqlite' or a postgresql+asyncpg:// URL: run the ledger tests on that database only",
    )


def postgres_server(config: pytest.Config) -> str | None:
    chosen = config.getoption(DB_OPTION)
    return chosen if chosen not in (None, "sqlite") else os.environ.get(POSTGRES_ENV)


def require(config: pytest.Config, database: Database) -> None:
    """Skip (or fail in CI) a case for `database` that the option or environment rules out."""
    chosen = config.getoption(DB_OPTION)
    if chosen is not None and (chosen == "sqlite") != (database == "sqlite"):
        pytest.skip(f"deselected by {DB_OPTION}={chosen}")
    if database == "postgres" and postgres_server(config) is None:
        if os.environ.get("CI"):
            pytest.fail(f"{POSTGRES_ENV} is required in CI")
        pytest.skip(f"{POSTGRES_ENV} not set")


@asynccontextmanager
async def database_url(
    config: pytest.Config, database: Database, tmp_path: Path
) -> AsyncGenerator[str]:
    """The URL of an empty database for one test, dropped afterwards on PostgreSQL."""
    require(config, database)
    server = postgres_server(config)
    if database == "sqlite" or server is None:
        yield f"sqlite+aiosqlite:///{tmp_path / 'ledger.db'}"
        return
    name = f"nvrn_t_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(server, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
        yield make_url(server).set(database=name).render_as_string(hide_password=False)
    finally:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await admin.dispose()


def engine_for(url: str) -> AsyncEngine:
    return create_sqlite_engine(url) if url.startswith("sqlite") else create_postgres_engine(url)
