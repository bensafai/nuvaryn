"""SQLite engine events."""

import threading
from pathlib import Path

import anyio
import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from nuvaryn.adapters.ledger import sqlite
from nuvaryn.adapters.ledger.sqlite import READ_ONLY, create_sqlite_engine


async def test_pragmas_and_immediate_write_lock(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'x.db'}"
    writer = create_sqlite_engine(url)
    other = create_sqlite_engine(url, busy_timeout_ms=50)
    try:
        async with writer.begin() as conn:
            assert (await conn.execute(text("PRAGMA journal_mode"))).scalar() == "wal"
            assert (await conn.execute(text("PRAGMA foreign_keys"))).scalar() == 1
            await conn.execute(text("CREATE TABLE t (x INTEGER)"))

        async with writer.begin() as conn:
            await conn.execute(text("SELECT 1"))
            # A second write transaction cannot even start: BEGIN IMMEDIATE holds the lock.
            with pytest.raises(OperationalError, match="locked"):
                async with other.begin() as blocked:
                    await blocked.execute(text("SELECT 1"))
            # Read-only connections use plain BEGIN and still read under WAL.
            async with other.connect() as raw:
                reader = await raw.execution_options(**{READ_ONLY: True})
                async with reader.begin():
                    assert (await reader.execute(text("SELECT count(*) FROM t"))).scalar() == 0
    finally:
        await writer.dispose()
        await other.dispose()


def test_read_mounts_is_empty_without_a_mount_command(monkeypatch: pytest.MonkeyPatch) -> None:
    def absent(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("/sbin/mount")

    def no_file(self: Path) -> bool:
        return False

    monkeypatch.setattr(sqlite.Path, "is_file", no_file)  # no /proc/mounts
    monkeypatch.setattr(sqlite.subprocess, "run", absent)

    assert sqlite.read_mounts() == []
    assert sqlite.filesystem_type(Path.cwd()) is None


def test_read_mounts_is_empty_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("no mount command on Windows")

    monkeypatch.setattr(sqlite.sys, "platform", "win32")
    monkeypatch.setattr(sqlite.subprocess, "run", unexpected)

    assert sqlite.read_mounts() == []


def test_a_cancelled_statement_does_not_block_the_loop_shutdown(tmp_path: Path) -> None:
    async def main() -> None:
        url = f"sqlite+aiosqlite:///{tmp_path / 'x.db'}"
        writer = create_sqlite_engine(url)
        blocked = create_sqlite_engine(url, busy_timeout_ms=300)
        async with writer.begin():
            with anyio.move_on_after(0.1):  # cancelled inside BEGIN IMMEDIATE
                async with blocked.begin():
                    pass
        # returns while the cancelled connection is still closing

    done = threading.Thread(target=anyio.run, args=(main,), daemon=True)
    done.start()
    done.join(10)
    assert not done.is_alive()
