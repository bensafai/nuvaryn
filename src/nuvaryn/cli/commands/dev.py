"""`nvrn dev`: the whole runtime in one process, restarted on source changes."""

from __future__ import annotations

import sys
import threading
from functools import partial
from typing import Annotated

import typer

from nuvaryn.cli.commands.runtime import run_role
from nuvaryn.cli.main import CliState
from nuvaryn.runtime.logging import configure_from_settings
from nuvaryn.runtime.roles import serve_dev
from nuvaryn.runtime.signals import on_stop_signals
from nuvaryn.runtime.supervisor import supervise


def dev(
    ctx: typer.Context,
    no_reload: Annotated[
        bool,
        typer.Option("--no-reload", help="Run without the supervisor. Sets dev.reload to false."),
    ] = False,
) -> None:
    """Run dispatcher, worker and executor in one process until SIGINT or SIGTERM."""
    state: CliState = ctx.obj
    root = state.root.resolve()
    loaded = state.load({"dev.reload": False} if no_reload else {})
    settings = loaded.settings
    if not settings.dev.reload:
        # the TestModel stand-in only under the test profile, elsewhere offline refuses
        run_role(partial(serve_dev, stand_in=loaded.profile == "test"), settings, root)
        return
    configure_from_settings(settings)  # the supervisor's own entries; the child configures its own
    command = [sys.executable, "-m", "nuvaryn", "--settings", str(state.settings_file.resolve())]
    if state.profile:
        command += ["--profile", state.profile]
    stop = threading.Event()
    with on_stop_signals(stop.set):
        code = supervise([*command, "dev", "--no-reload"], root, stop=stop)
    if code:
        raise typer.Exit(code)
