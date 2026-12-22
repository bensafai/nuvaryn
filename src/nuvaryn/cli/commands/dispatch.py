"""`nvrn dispatch`: store a manual trigger event for the dispatcher."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Annotated, Any

import anyio
import typer

from nuvaryn.adapters.ledger.repo import SqlEventInbox, SqlLedger
from nuvaryn.cli.errors import ExitCode, fail
from nuvaryn.cli.main import CliState
from nuvaryn.ingestion.domain.events import IncomingEvent, Stored, StoreResult, UnstorablePayload
from nuvaryn.ingestion.domain.work_keys import manual_delivery_id
from nuvaryn.runtime.clock import SystemClock
from nuvaryn.runtime.roles import PendingMigrations, ledger_engine, require_current_schema
from nuvaryn.settings import Settings


async def _store(settings: Settings, root: Path, event: IncomingEvent) -> StoreResult:
    engine = ledger_engine(settings, root)
    try:
        await require_current_schema(engine)
        return await SqlEventInbox(SqlLedger(engine, SystemClock()), SystemClock()).store(event)
    finally:
        await engine.dispose()


def _payload(path: Path | None) -> Any:
    if path is None:
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(ExitCode.USAGE, f"--payload {path}: {exc}")


def dispatch(
    ctx: typer.Context,
    agent: str,
    key: Annotated[str, typer.Option("--key", help="Work key suffix.")] = "default",
    payload: Annotated[Path | None, typer.Option("--payload", help="JSON file.")] = None,
    idempotency_key: Annotated[str | None, typer.Option("--idempotency-key")] = None,
) -> None:
    """Insert a manual trigger event for AGENT and print its event ID."""
    state: CliState = ctx.obj
    event = IncomingEvent(
        source="manual",
        source_instance="cli",
        delivery_id=manual_delivery_id(agent, idempotency_key or uuid.uuid4().hex),
        event_type="manual",
        actor=None,
        event_time=SystemClock().now(),
        payload={"key": key, "data": _payload(payload)},
        target_agent=agent,
        trace_id=uuid.uuid4().hex,
    )
    try:
        result = anyio.run(_store, state.load().settings, state.root.resolve(), event)
    except PendingMigrations as exc:
        fail(ExitCode.PENDING_MIGRATIONS, str(exc))
    except UnstorablePayload as exc:
        fail(ExitCode.USAGE, str(exc))
    duplicate = not isinstance(result, Stored)
    if state.json:
        typer.echo(json.dumps({"event_id": result.id, "duplicate": duplicate}))
    else:
        typer.echo(str(result.id))
