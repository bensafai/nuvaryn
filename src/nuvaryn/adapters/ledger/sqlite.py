"""SQLite engine for the ledger.

WAL, busy_timeout and foreign keys on every connection. The driver's own transaction handling is
switched off so that the `begin` event controls BEGIN: write transactions take the database-wide
write lock up front with BEGIN IMMEDIATE, read-only connections (execution option
`READ_ONLY`) use plain BEGIN.

Waiting writers poll for the lock in no fair order, so the timeout is far above any single wait:
with 5 s a busy Windows machine failed writes with `database is locked`.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

READ_ONLY = "nuvaryn_read_only"


def _stop_once(connection: Any) -> None:
    """Make `stop()` of an aiosqlite connection safe to call twice.

    A statement cancelled twice makes SQLAlchemy call `stop()` while its own graceful close still
    runs. That close then calls `stop()` again and awaits a worker thread that has already ended,
    which hangs the shutdown of the event loop.
    """
    stop = connection.stop
    stopping: list[asyncio.Future[Any] | None] = []

    def once() -> asyncio.Future[Any] | None:
        if not stopping:
            stopping.append(stop())
        return stopping[0]

    connection.stop = once


def create_sqlite_engine(url: str, *, busy_timeout_ms: int = 30_000) -> AsyncEngine:
    engine = create_async_engine(url)

    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_connection: Any, _record: Any) -> None:  # pyright: ignore[reportUnusedFunction]
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
        _stop_once(dbapi_connection.driver_connection)

    @event.listens_for(engine.sync_engine, "begin")
    def _on_begin(conn: Connection) -> None:  # pyright: ignore[reportUnusedFunction]
        read_only = conn.get_execution_options().get(READ_ONLY, False)
        conn.exec_driver_sql("BEGIN" if read_only else "BEGIN IMMEDIATE")

    return engine


# SQLite locking is unreliable on these (https://www.sqlite.org/useovernet.html).
NETWORK_FILESYSTEMS = frozenset(
    {"nfs", "nfs4", "cifs", "smbfs", "smb3", "afpfs", "webdav", "9p", "sshfs", "fuse.sshfs"}
)
_BSD_MOUNT = re.compile(r" on (.+) \(([^,)]+)")


def read_mounts() -> list[tuple[str, str]]:
    """(mount point, filesystem type) of every mount: /proc/mounts on Linux, `mount` elsewhere.

    No mounts on Windows or when neither source can be read: the check cannot tell, never crashes.
    """
    if sys.platform == "win32":
        return []
    proc = Path("/proc/mounts")
    try:
        if proc.is_file():
            rows = (line.split() for line in proc.read_text().splitlines())
            return [(r[1].replace("\\040", " "), r[2]) for r in rows if len(r) >= 3]
        out = subprocess.run(["/sbin/mount"], capture_output=True, text=True, check=False).stdout
    except OSError:
        return []
    return [(m.group(1), m.group(2)) for m in map(_BSD_MOUNT.search, out.splitlines()) if m]


def filesystem_type(path: Path) -> str | None:
    """Type of the filesystem holding `path`: the longest mount point that contains it."""
    resolved = path.resolve()
    best: tuple[int, str] | None = None
    for mount_point, fs_type in read_mounts():
        mp = Path(mount_point)
        if (resolved == mp or mp in resolved.parents) and (
            best is None or len(mount_point) > best[0]
        ):
            best = (len(mount_point), fs_type)
    return best[1] if best else None
