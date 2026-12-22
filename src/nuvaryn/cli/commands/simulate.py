"""`nvrn simulate FIXTURE [--real-models]`: replay a recorded webhook
through the API, dispatcher, worker and executor on a temporary ledger."""

from __future__ import annotations

import json
import secrets
import tempfile
from pathlib import Path
from typing import Annotated, Any

import anyio
import httpx
import typer
from pydantic_ai.exceptions import UserError
from sqlalchemy import select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.agents.registry import RegistryError, load_registry
from nuvaryn.api.app import create_app
from nuvaryn.cli.commands.approvals import printable
from nuvaryn.cli.errors import ExitCode, fail
from nuvaryn.cli.main import CliState
from nuvaryn.ingestion.dispatcher import work_item_rules
from nuvaryn.runtime.clock import SystemClock
from nuvaryn.runtime.logging import configure_from_settings
from nuvaryn.runtime.roles import role_embedder, role_models
from nuvaryn.settings import Settings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.runtime import Runtime, make_fake_model
from nuvaryn.testing.webhooks import signed_webhook_request


class SimulationError(Exception):
    pass


def _fixture(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(ExitCode.USAGE, f"{path}: {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("payload"), dict):  # pyright: ignore[reportUnknownMemberType]
        fail(ExitCode.USAGE, f"{path}: expected an object with a 'payload' object")
    return data  # pyright: ignore[reportUnknownVariableType]


async def _report(ledger: SqlLedger, event_id: int) -> dict[str, Any]:
    e, r, w, a, p = s.trigger_events, s.runs, s.work_items, s.approvals, s.plans
    async with ledger.engine.connect() as conn:
        event = (
            (
                await conn.execute(
                    select(e.c.id, e.c.event_type, e.c.state, e.c.outcome_reason).where(
                        e.c.id == event_id
                    )
                )
            )
            .mappings()
            .one()
        )
        runs = await conn.execute(
            select(
                r.c.id, r.c.agent_name.label("agent"), w.c.work_key, r.c.state, r.c.failure_reason
            )
            .join(w, w.c.id == r.c.work_item_id)
            .order_by(r.c.id)
        )
        approvals = await conn.execute(
            select(a.c.id, p.c.run_id, a.c.state).join(p, p.c.id == a.c.plan_id).order_by(a.c.id)
        )
        return {
            "event": dict(event),
            "runs": [dict(m) for m in runs.mappings()],
            "approvals": [dict(m) for m in approvals.mappings()],
        }


async def _simulate(settings: Settings, fixture: dict[str, Any], real_models: bool) -> Any:
    source = str(fixture.get("source", "github"))
    instance = str(fixture.get("instance", "github.com"))
    # A throwaway secret: the replay signs and verifies its own delivery.
    sources = {source: {instance: {"secrets": [secrets.token_hex(16)]}}}
    settings = settings.override(ingestion__sources=sources)
    registry = load_registry(settings)
    with tempfile.TemporaryDirectory(prefix="nvrn-simulate-") as tmp:
        engine = create_sqlite_engine(f"sqlite+aiosqlite:///{Path(tmp) / 'ledger.db'}")
        try:
            await upgrade_head(engine)
            clock = ControllableClock(SystemClock().now())
            ledger = SqlLedger(
                engine,
                clock,
                work_item_rules=work_item_rules(settings),
                budget_timezone=settings.budget.timezone,
            )
            request = signed_webhook_request(
                settings.ingestion,
                source,
                str(fixture.get("event", "")),
                fixture["payload"],
                instance=instance,
                delivery=fixture.get("delivery"),
            )
            transport = httpx.ASGITransport(app=create_app(settings, ledger, clock))
            async with httpx.AsyncClient(transport=transport, base_url="http://simulate") as client:
                response = await client.post(**request)
            if response.status_code != 202:
                raise SimulationError(f"webhook refused: {response.status_code} {response.text}")
            if real_models:
                models = role_models(settings)
            else:
                models = {
                    role: make_fake_model(settings, role=role) for role in settings.models.roles
                }
            runtime = Runtime(ledger, clock, settings, registry, models)
            if real_models:
                runtime.embedder = role_embedder(settings)
            await runtime.drain()
            return await _report(ledger, response.json()["event_id"])
        finally:
            await engine.dispose()


def _print(report: dict[str, Any]) -> None:
    event = report["event"]
    reason = f" ({event['outcome_reason']})" if event["outcome_reason"] else ""
    typer.echo(f"event {event['id']} {printable(event['event_type'])}: {event['state']}{reason}")
    for run in report["runs"]:
        failure = f" ({run['failure_reason']})" if run["failure_reason"] else ""
        typer.echo(
            f"run {run['id']} {run['agent']} {printable(run['work_key'])}: {run['state']}{failure}"
        )
    for approval in report["approvals"]:
        typer.echo(f"approval {approval['id']} for run {approval['run_id']}: {approval['state']}")


def simulate(
    ctx: typer.Context,
    fixture: Path,
    real_models: Annotated[
        bool, typer.Option("--real-models", help="Call the configured providers.")
    ] = False,
) -> None:
    """Replay a recorded webhook FIXTURE end to end on a temporary ledger with fake models."""
    state: CliState = ctx.obj
    loaded = state.load()
    if real_models and loaded.profile == "test":
        fail(ExitCode.USAGE, "--real-models is refused under the test profile")
    data = _fixture(fixture)
    configure_from_settings(loaded.settings)
    try:
        report = anyio.run(_simulate, loaded.settings, data, real_models)
    except (SimulationError, RegistryError, ValueError) as exc:
        fail(ExitCode.FAILED, str(exc))
    except UserError as exc:  # provider without credentials, e.g. no API key
        fail(ExitCode.SETTINGS_INVALID, f"{exc}\nset NUVARYN_PROVIDERS__<PROVIDER>__API_KEY")
    if state.json:
        typer.echo(json.dumps(report))
    else:
        _print(report)
