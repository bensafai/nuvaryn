"""Reload supervisor of `nvrn dev`: restart the child process when a `.py` file changes.

Polls modification times with the stdlib (no watcher dependency). The child is stopped like an
operator would: SIGTERM on POSIX, CTRL_BREAK_EVENT to its own process group on Windows. It then
gets its shutdown grace period to release leases before it is killed.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

SKIPPED = {".venv", ".git", "__pycache__", "var", "node_modules"}


def snapshot(root: Path) -> dict[Path, int]:
    return {
        path: path.stat().st_mtime_ns
        for path in root.rglob("*.py")
        if not SKIPPED.intersection(path.relative_to(root).parts)
    }


def supervise(
    command: list[str],
    root: Path,
    *,
    stop: threading.Event,
    poll_s: float = 1.0,
    grace_s: float = 30.0,
) -> int | None:
    """Run `command` in `root` until `stop` is set, restarting it on every source change.

    Returns the child's exit code when it stops on its own (exit 5 on pending
    migrations), None when `stop` ended it.
    """
    seen = snapshot(root)
    child = _start(command, root)
    try:
        while not stop.wait(poll_s):
            if (code := child.poll()) is not None:
                return code
            if (now := snapshot(root)) != seen:
                seen = now
                _stop(child, grace_s)
                child = _start(command, root)
    finally:
        _stop(child, grace_s)
    return None


def _start(command: list[str], root: Path) -> subprocess.Popen[bytes]:
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP
        return subprocess.Popen(command, cwd=root, creationflags=flags)  # noqa: S603
    # Own session: Ctrl+C reaches only the supervisor, which then sends the child one SIGTERM
    return subprocess.Popen(command, cwd=root, start_new_session=True)  # noqa: S603


def _stop(child: subprocess.Popen[bytes], grace_s: float) -> None:
    if child.poll() is not None:
        return
    if sys.platform == "win32":
        import signal

        child.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        child.terminate()
    try:
        child.wait(grace_s)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
