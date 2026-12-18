"""`nvrn doctor`: pass, warn or fail per check, exit 1 on any fail."""

from __future__ import annotations

import json
import platform
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import anyio
import typer
from sqlalchemy import text

from nuvaryn.adapters.ledger import sqlite
from nuvaryn.adapters.ledger.migrations import (
    PROJECT_DIR,
    PROJECT_VERSION_TABLE,
    pending_revisions,
    revision_status,
)
from nuvaryn.agents.contract import WebhookTrigger
from nuvaryn.agents.registry import RegistryError, load_registry
from nuvaryn.cli import preflight
from nuvaryn.cli.errors import ExitCode
from nuvaryn.cli.main import CliState
from nuvaryn.routing.prices import SnapshotPriceBook
from nuvaryn.runtime.roles import ledger_engine, sqlite_file
from nuvaryn.settings import Settings

Status = Literal["pass", "warn", "fail"]


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    status: Status
    detail: str


@dataclass(frozen=True, slots=True)
class DoctorContext:
    settings: Settings
    root: Path


type CheckFn = Callable[[DoctorContext], Awaitable[Check]]
CHECKS: list[CheckFn] = []


def check(fn: CheckFn) -> CheckFn:
    """Register a check. Checks run in registration order."""
    CHECKS.append(fn)
    return fn


@check
async def python_check(ctx: DoctorContext) -> Check:
    return Check("python", "pass", platform.python_version())


@check
async def extras_check(ctx: DoctorContext) -> Check:
    if missing := preflight.missing_extras(ctx.settings):
        return Check("extras", "fail", "install with: " + preflight.install_command(missing))
    modules = preflight.EXTRA_MODULES
    installed = [extra for extra, mod in modules.items() if preflight.module_available(mod)]
    return Check("extras", "pass", "installed: " + (", ".join(installed) or "none"))


@check
async def filesystem_check(ctx: DoctorContext) -> Check:
    path = sqlite_file(ctx.settings, ctx.root)
    if path is None:
        return Check("filesystem", "pass", "server database")
    fs_type = sqlite.filesystem_type(path.parent if path.parent.exists() else ctx.root)
    if fs_type in sqlite.NETWORK_FILESYSTEMS:
        return Check("filesystem", "fail", f"embedded database on network filesystem {fs_type}")
    return Check("filesystem", "pass", fs_type or "unknown")


async def _probe(ctx: DoctorContext) -> tuple[bool, str, list[str], list[str]]:
    """(reachable, detail, pending framework revisions, pending project revisions)."""
    path = sqlite_file(ctx.settings, ctx.root)
    if path is not None and not path.is_file():
        return False, f"{path} does not exist, run nvrn migrate", [], []
    try:  # a missing driver extra fails here, at engine creation
        engine = ledger_engine(ctx.settings, ctx.root)
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}", [], []
    project_dir = ctx.root / PROJECT_DIR
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        project: list[str] = []
        if (project_dir / "env.py").is_file():
            project = (await revision_status(engine, project_dir, PROJECT_VERSION_TABLE))[1]
        return True, engine.dialect.name, await pending_revisions(engine), project
    except Exception as exc:  # any driver error means unreachable
        return False, f"{type(exc).__name__}: {exc}", [], []
    finally:
        await engine.dispose()


@check
async def database_check(ctx: DoctorContext) -> Check:
    reachable, detail, _, _ = await _probe(ctx)
    return Check("database", "pass" if reachable else "fail", detail)


@check
async def migrations_check(ctx: DoctorContext) -> Check:
    reachable, _, framework, project = await _probe(ctx)
    if not reachable:
        return Check("migrations", "fail", "database unreachable, run nvrn migrate")
    if framework or project:
        detail = f"{len(framework)} framework, {len(project)} project pending, run nvrn migrate"
        return Check("migrations", "fail", detail)
    return Check("migrations", "pass", "up to date")


@check
async def credentials_check(ctx: DoctorContext) -> Check:
    """Per role and chain entry. A hosted provider without a key fails. An `openai_compatible`
    endpoint may run without one, so it only warns."""
    if ctx.settings.models.offline:
        return Check("credentials", "pass", "offline, no provider requests")
    m = ctx.settings.models
    entries = sorted(
        {
            (role, e.provider)
            for roles in (m.roles, m.embedding_roles)
            for role, chain in roles.items()
            for e in chain.chain
        }
    )
    keyed = {p for p, cfg in ctx.settings.providers.items() if cfg.api_key is not None}
    missing = [f"{role}: {p}" for role, p in entries if p not in keyed]
    if any(not entry.endswith("openai_compatible") for entry in missing):
        return Check("credentials", "fail", "no key for " + ", ".join(missing))
    if missing:
        return Check("credentials", "warn", "no key for " + ", ".join(missing))
    return Check("credentials", "pass", ", ".join(f"{r}: {p}" for r, p in entries) or "no roles")


@check
async def webhooks_check(ctx: DoctorContext) -> Check:
    """Every webhook source an enabled agent listens on has a secret."""
    try:
        registry = load_registry(ctx.settings)
    except RegistryError as exc:
        return Check("webhooks", "fail", f"agents do not load, run nvrn agents:check: {exc}")
    needed = {
        t.source
        for reg in registry.values()
        for t in reg.contract.triggers
        if isinstance(t, WebhookTrigger)
    }
    missing = sorted(src for src in needed if not ctx.settings.ingestion.sources.get(src))
    if missing:
        detail = "no secret for " + ", ".join(f"ingestion.sources.{src}" for src in missing)
        return Check("webhooks", "fail", detail)
    return Check("webhooks", "pass", "secrets for: " + (", ".join(sorted(needed)) or "none needed"))


@check
async def api_tokens_check(ctx: DoctorContext) -> Check:
    tokens = ctx.settings.api.tokens
    if not tokens:
        return Check("api-tokens", "warn", "no api.tokens: the control API refuses every request")
    return Check(
        "api-tokens", "pass", ", ".join(f"{n} ({t.scope})" for n, t in sorted(tokens.items()))
    )


@check
async def prices_check(ctx: DoctorContext) -> Check:
    m = ctx.settings.models
    book = SnapshotPriceBook(m.prices)
    chains = [*m.roles.values(), *m.embedding_roles.values()]
    entries = {(e.provider, e.model) for c in chains for e in c.chain}
    unpriced = sorted(f"{p}:{name}" for p, name in entries if book.price(p, name) is None)
    if unpriced:
        return Check("prices", "warn", "no price entry: " + ", ".join(unpriced))
    return Check("prices", "pass", f"{len(entries)} models priced")


async def run_checks(settings: Settings, root: Path) -> list[Check]:
    ctx = DoctorContext(settings, root)
    return [await fn(ctx) for fn in CHECKS]


def doctor(ctx: typer.Context) -> None:
    """Check the installation, settings, database and migrations."""
    state: CliState = ctx.obj
    settings = state.load(credentials_optional=True).settings
    checks = anyio.run(run_checks, settings, state.root.resolve())
    if state.json:
        typer.echo(json.dumps([asdict(c) for c in checks], indent=2))
    else:
        for c in checks:
            typer.echo(f"{c.status:<5} {c.name:<12} {c.detail}")
    if any(c.status == "fail" for c in checks):
        raise typer.Exit(int(ExitCode.FAILED))
