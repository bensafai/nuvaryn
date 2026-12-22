"""Ctrl+C under `nvrn dev`: the terminal sends SIGINT to the foreground group.

The reload child must get exactly one stop signal (the supervisor's SIGTERM), not SIGINT and then
SIGTERM, which the second-signal rule turns into a KeyboardInterrupt traceback.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
GRACE_S = 5

CHILD = """
import threading, time
from nuvaryn.runtime.signals import on_stop_signals
stop = threading.Event()
with on_stop_signals(stop.set):
    print("ready", flush=True)
    stop.wait()
    time.sleep(0.5)  # the shutdown work a second signal would interrupt
print("stopped cleanly", flush=True)
"""

SUPERVISOR = """
import sys, threading
from pathlib import Path
from nuvaryn.runtime.signals import on_stop_signals
from nuvaryn.runtime.supervisor import supervise
stop = threading.Event()
with on_stop_signals(stop.set):
    supervise([sys.executable, sys.argv[1]], Path(sys.argv[2]), stop=stop, poll_s=0.1, grace_s=5)
"""


def test_sigint_to_the_group_stops_the_child_once_without_a_traceback(tmp_path: Path) -> None:
    assert sys.platform != "win32"  # narrows os.killpg for the type checker
    (tmp_path / "child.py").write_text(textwrap.dedent(CHILD))
    (tmp_path / "supervisor.py").write_text(textwrap.dedent(SUPERVISOR))
    proc = subprocess.Popen(  # noqa: S603  # fixed argv: this interpreter and the scripts above
        [
            sys.executable,
            str(tmp_path / "supervisor.py"),
            str(tmp_path / "child.py"),
            str(tmp_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,  # its own group, like a terminal's foreground job
    )
    assert proc.stdout is not None
    assert proc.stdout.readline() == b"ready\n"
    time.sleep(0.2)

    os.killpg(proc.pid, signal.SIGINT)  # what Ctrl+C does
    out, err = proc.communicate(timeout=GRACE_S + 5)

    assert proc.returncode == 0, err.decode()
    assert b"Traceback" not in err, err.decode()
    assert b"stopped cleanly" in out
