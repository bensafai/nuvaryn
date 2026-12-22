"""`nvrn serve`, `nvrn worker`, `nvrn scheduler`: one runtime role per process."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Annotated, cast

import anyio
import typer
from pydantic_ai.exceptions import UserError

from nuvaryn.agents.registry import RegistryError
from nuvaryn.cli.errors import ExitCode, fail
from nuvaryn.cli.main import CliState
from nuvaryn.orchestration.worker import WorkerSingletonHeld
from nuvaryn.runtime.logging import configure_from_settings
from nuvaryn.runtime.roles import (
    ApiPortInUse,
    PendingMigrations,
    serve_api,
    serve_scheduler,
    serve_worker,
)
from nuvaryn.runtime.signals import on_stop_signals
from nuvaryn.settings import Settings

type Role = Callable[[Settings, Path, anyio.Event], Awaitable[None]]


async def _serve(role: Role, settings: Settings, root: Path) -> None:
    stop = anyio.Event()
    loop = asyncio.get_running_loop()
    with on_stop_signals(lambda: loop.call_soon_threadsafe(stop.set)):
        await role(settings, root, stop)


def _sole(exc: BaseException) -> BaseException:
    """The one error inside nested task-group wrappers, else EXC unchanged."""
    if not isinstance(exc, BaseExceptionGroup):
        return exc
    group = cast("BaseExceptionGroup[BaseException]", exc)
    return _sole(group.exceptions[0]) if len(group.exceptions) == 1 else group


def run_role(role: Role, settings: Settings, root: Path) -> None:
    """Run ROLE until SIGINT, SIGTERM or SIGBREAK, startup errors mapped to exit codes."""
    configure_from_settings(settings)
    try:
        try:
            anyio.run(_serve, role, settings, root)
        except BaseExceptionGroup as group:  # task groups wrap even a single startup error
            raise _sole(group) from None
    except PendingMigrations as exc:
        fail(ExitCode.PENDING_MIGRATIONS, str(exc))
    except WorkerSingletonHeld as exc:
        fail(ExitCode.CONFLICT, str(exc))
    except ApiPortInUse as exc:
        fail(ExitCode.CONFLICT, str(exc))
    except RegistryError as exc:
        fail(ExitCode.FAILED, str(exc))
    except UserError as exc:  # provider without credentials, e.g. no API key
        hint = "set NUVARYN_PROVIDERS__<PROVIDER>__API_KEY"
        fail(ExitCode.SETTINGS_INVALID, f"{exc}\n{hint}")


def _run(ctx: typer.Context, role: Role) -> None:
    state: CliState = ctx.obj
    run_role(role, state.load().settings, state.root.resolve())


def serve(
    ctx: typer.Context,
    port: Annotated[int | None, typer.Option("--port", help="Overrides api.port.")] = None,
) -> None:
    """Run the HTTP API until SIGINT or SIGTERM."""
    state: CliState = ctx.obj
    settings = state.load({} if port is None else {"api.port": port}).settings
    run_role(serve_api, settings, state.root.resolve())


def worker(ctx: typer.Context) -> None:
    """Run dispatcher, housekeeping, runs and executions until SIGINT or SIGTERM."""
    state: CliState = ctx.obj
    loaded = state.load()
    # the TestModel stand-in only under the test profile, elsewhere offline refuses
    role = partial(serve_worker, stand_in=loaded.profile == "test")
    run_role(role, loaded.settings, state.root.resolve())


def scheduler(ctx: typer.Context) -> None:
    """Store schedule trigger events until SIGINT or SIGTERM."""
    _run(ctx, serve_scheduler)
