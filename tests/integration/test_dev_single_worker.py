"""`nvrn dev`: worker and executor in one process, graceful stop, reloading.

The supervisor restarts the child on a source change. SIGINT/SIGTERM set the stop
event, slots stop claiming, in-flight work gets `worker.shutdown_grace_s`, then leases are released.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import anyio
import pytest
from sqlalchemy import select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.orchestration.ports import AttemptOutcome, Claimed
from nuvaryn.orchestration.run_loop import RunLoop
from nuvaryn.orchestration.worker import Worker
from nuvaryn.runtime import supervisor
from nuvaryn.runtime.signals import on_stop_signals
from nuvaryn.settings.models import Settings, WorkerSettings
from nuvaryn.testing.clock import ControllableClock

from .conftest import run_cli
from .test_run_limits import (
    MODELS,
    _contract,  # pyright: ignore[reportPrivateUsage]
    _queue,  # pyright: ignore[reportPrivateUsage]
    ledger,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)


async def _idle() -> bool:
    return False


def _counting(state: dict[str, int], key: str) -> Callable[[], Awaitable[bool]]:
    """A step that holds its slot briefly and records the highest concurrency seen."""

    async def step() -> bool:
        state[key] += 1
        state[f"max_{key}"] = max(state[f"max_{key}"], state[key])
        await anyio.sleep(0.02)
        state[key] -= 1
        return True

    return step


async def test_slots_follow_worker_settings_and_stop_ends_serving() -> None:
    settings = WorkerSettings(run_slots=3, executor_slots=2, claim_poll_s=0.01)
    state = {"runs": 0, "max_runs": 0, "execs": 0, "max_execs": 0}
    worker = Worker(
        settings,
        run_step=_counting(state, "runs"),
        execution_step=_counting(state, "execs"),
        housekeeping_step=_idle,
        housekeeping_s=0.01,
    )
    stop = anyio.Event()
    with anyio.fail_after(5):
        async with anyio.create_task_group() as tg:
            tg.start_soon(worker.serve, stop)
            await anyio.sleep(0.2)
            stop.set()
    assert (state["max_runs"], state["max_execs"]) == (3, 2)
    assert (state["runs"], state["execs"]) == (0, 0)  # in-flight steps finished within grace


async def test_no_claims_after_stop(ledger: SqlLedger) -> None:  # noqa: F811
    calls: list[float] = []

    async def step() -> bool:
        calls.append(time.monotonic())
        return False

    worker = Worker(
        WorkerSettings(run_slots=1, executor_slots=1, claim_poll_s=0.01),
        run_step=step,
        execution_step=_idle,
        housekeeping_step=_idle,
        housekeeping_s=0.01,
    )
    stop = anyio.Event()
    stop.set()
    with anyio.fail_after(5):
        await worker.serve(stop)
    assert calls == []


class _Hanging:
    def __init__(self) -> None:
        self.started = anyio.Event()

    async def run(self, claimed: Claimed) -> AttemptOutcome:
        self.started.set()
        await anyio.sleep_forever()
        raise AssertionError("unreachable")


async def test_stop_releases_run_leases_after_the_grace_period(ledger: SqlLedger) -> None:  # noqa: F811
    run_id = await _queue(ledger, _contract())
    settings = Settings.model_validate(
        {
            "budget": {"daily_cap_usd": "5"},
            "models": MODELS,
            "worker": {"run_slots": 1, "claim_poll_s": 0.01, "shutdown_grace_s": 0},
        }
    )
    runner = _Hanging()
    clock = ControllableClock(1_800_000_000_000_000)
    loop = RunLoop(ledger, clock, runner, worker_id="dev-1", settings=settings)
    worker = Worker(
        settings.worker,
        run_step=loop.run_once,
        execution_step=_idle,
        housekeeping_step=_idle,
        housekeeping_s=0.01,
    )
    stop = anyio.Event()
    with anyio.fail_after(5):
        async with anyio.create_task_group() as tg:
            tg.start_soon(worker.serve, stop)
            await runner.started.wait()
            stop.set()

    async with ledger.transaction() as session:
        row = (
            await session.connection.execute(
                select(s.runs.c.state, s.runs.c.lease_owner).where(s.runs.c.id == run_id)
            )
        ).one()
    assert tuple(row) == ("queued", None)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signal delivery")
def test_sigint_sets_the_stop_event_and_restores_the_handler() -> None:
    before = signal.getsignal(signal.SIGINT)
    stopped = threading.Event()
    with on_stop_signals(stopped.set):
        os.kill(os.getpid(), signal.SIGINT)
        assert stopped.wait(2)
    assert signal.getsignal(signal.SIGINT) is before


def test_no_reload_serves_in_process_and_reload_runs_the_supervisor(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    served: list[tuple[Path, bool]] = []
    supervised: list[list[str]] = []

    async def fake_serve(
        settings: Settings, root: Path, stop: anyio.Event, *, stand_in: bool = False
    ) -> None:
        served.append((root, stand_in))

    def fake_supervise(command: list[str], root: Path, *, stop: threading.Event) -> None:
        supervised.append(command)

    monkeypatch.setattr("nuvaryn.cli.commands.dev.serve_dev", fake_serve)
    monkeypatch.setattr("nuvaryn.cli.commands.dev.supervise", fake_supervise)

    code, _, err = run_cli(project, "dev", "--no-reload")
    assert code == 0, err
    assert served == [(project.resolve(), False)]  # the stand-in only under the test profile
    assert supervised == []
    assert run_cli(project, "--profile", "test", "dev", "--no-reload")[0] == 0
    assert served[-1] == (project.resolve(), True)

    assert run_cli(project, "dev")[0] == 0
    assert len(supervised) == 1
    assert supervised[0][-2:] == ["dev", "--no-reload"]


def test_supervisor_restarts_the_child_when_a_source_file_changes(tmp_path: Path) -> None:
    starts = tmp_path / "starts.txt"
    source = tmp_path / "app.py"
    source.write_text("x = 1\n", encoding="utf-8")
    child = (
        "import pathlib, time, sys\n"
        f"p = pathlib.Path({str(starts)!r})\n"
        "p.write_text(p.read_text() + 'x' if p.exists() else 'x')\n"
        "time.sleep(60)\n"
    )
    stop = threading.Event()
    thread = threading.Thread(
        target=supervisor.supervise,
        args=([sys.executable, "-c", child], tmp_path),
        kwargs={"stop": stop, "poll_s": 0.05},
    )
    thread.start()
    try:
        _wait_for(lambda: starts.exists() and starts.read_text() == "x")
        time.sleep(0.1)
        source.write_text("x = 2\n", encoding="utf-8")
        os.utime(source, (time.time() + 5, time.time() + 5))
        _wait_for(lambda: starts.read_text() == "xx")
    finally:
        stop.set()
        thread.join(10)
    assert not thread.is_alive()


def _wait_for(condition: Callable[[], bool], timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.02)
