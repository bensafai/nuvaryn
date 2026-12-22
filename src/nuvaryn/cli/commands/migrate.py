"""`nvrn migrate`, `migrate:status`, `make:migration`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import anyio
import typer
from alembic.util.exc import CommandError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from nuvaryn.adapters.ledger.migrations import (
    PROJECT_DIR,
    PROJECT_VERSION_TABLE,
    empty_head,
    make_project_revision,
    revision_status,
    upgrade_head,
)
from nuvaryn.cli.errors import ExitCode, fail
from nuvaryn.cli.main import CliState
from nuvaryn.runtime.roles import ledger_engine, sqlite_file
from nuvaryn.settings import Settings


async def _migrate(settings: Settings, root: Path, framework: bool, project: bool) -> None:
    if (db := sqlite_file(settings, root)) is not None:
        db.parent.mkdir(parents=True, exist_ok=True)
    engine = ledger_engine(settings, root)
    try:
        if framework:
            await upgrade_head(engine)
        if project and (root / PROJECT_DIR / "env.py").is_file():
            await upgrade_head(engine, root / PROJECT_DIR)
    finally:
        await engine.dispose()


def migrate(
    ctx: typer.Context,
    framework_only: Annotated[bool, typer.Option("--framework-only")] = False,
    project_only: Annotated[bool, typer.Option("--project-only")] = False,
) -> None:
    """Apply framework migrations first, then project migrations."""
    if framework_only and project_only:
        fail(ExitCode.USAGE, "--framework-only and --project-only exclude each other")
    state: CliState = ctx.obj
    root = state.root.resolve()
    anyio.run(_migrate, state.load().settings, root, not project_only, not framework_only)
    typer.echo("migrations applied", err=True)


async def _status(settings: Settings, root: Path) -> dict[str, Any]:
    db = sqlite_file(settings, root)
    # Connecting would create a missing file. An empty in-memory database reports the same status.
    missing = db is not None and not db.exists()
    engine = (
        create_async_engine("sqlite+aiosqlite://") if missing else ledger_engine(settings, root)
    )
    project_dir = root / PROJECT_DIR
    try:
        current, pending = await revision_status(engine)
        status: dict[str, Any] = {"framework": {"current": current, "pending": pending}}
        status["project"] = None
        if (project_dir / "env.py").is_file():
            current, pending = await revision_status(engine, project_dir, PROJECT_VERSION_TABLE)
            status["project"] = {"current": current, "pending": pending}
        return status
    finally:
        await engine.dispose()


def migrate_status(ctx: typer.Context) -> None:
    """Applied and pending revisions per environment. Exit 5 if framework ones are pending."""
    state: CliState = ctx.obj
    status = anyio.run(_status, state.load().settings, state.root.resolve())
    if state.json:
        typer.echo(json.dumps(status, indent=2))
    else:
        for name, env in status.items():
            if env is None:
                typer.echo(f"{name}: no migrations directory")
                continue
            pending = ", ".join(env["pending"]) or "none"
            typer.echo(f"{name}: current {env['current'] or 'none'}, pending {pending}")
    if status["framework"]["pending"]:
        fail(ExitCode.PENDING_MIGRATIONS, "framework migrations are pending: run nvrn migrate")


def make_migration(ctx: typer.Context, message: str) -> None:
    """Create an empty project migration in migrations/, or print the unapplied empty one."""
    state: CliState = ctx.obj
    root = state.root.resolve()
    if (head := empty_head(root / PROJECT_DIR)) is not None:
        try:
            pending = anyio.run(_status, state.load().settings, root)["project"]["pending"]
        except (SQLAlchemyError, OSError, CommandError) as exc:
            typer.echo(
                f"warning: cannot tell whether {head.revision} is applied, "
                f"creating a new revision: {type(exc).__name__}: {exc}",
                err=True,
            )
        else:
            if head.revision in pending:
                typer.echo(str(Path(head.path)))
                return
    typer.echo(str(make_project_revision(root / PROJECT_DIR, message)))
