"""PostgreSQL engine for the ledger (asyncpg, `postgres` extra).

The password never sits in `database.url`: it comes from the
secret `database.password` and is set on the URL object only here. Claims on this dialect use
`FOR UPDATE SKIP LOCKED` (repo.py), so parallel workers never wait on a row another one holds.
"""

from __future__ import annotations

from pydantic import SecretStr
from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def create_postgres_engine(url: str, password: SecretStr | None = None) -> AsyncEngine:
    target = make_url(url)
    if password is not None:
        target = target.set(password=password.get_secret_value())
    # pre-ping drops connections the server closed while a worker sat idle
    return create_async_engine(target, pool_pre_ping=True)
