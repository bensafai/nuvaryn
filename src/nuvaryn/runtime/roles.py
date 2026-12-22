"""Composition of runtime roles from settings."""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import socket
import uuid
from collections.abc import AsyncGenerator, Callable, Generator
from pathlib import Path
from typing import Any

import anyio
import uvicorn
from pydantic_ai.embeddings import EmbeddingModel, infer_embedding_model
from pydantic_ai.embeddings.test import TestEmbeddingModel
from pydantic_ai.embeddings.wrapper import WrapperEmbeddingModel
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, infer_model
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.providers import infer_provider_class
from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from nuvaryn import hooks
from nuvaryn.adapters.github.read_client import read_clients
from nuvaryn.adapters.ledger.migrations import pending_revisions
from nuvaryn.adapters.ledger.postgres import create_postgres_engine
from nuvaryn.adapters.ledger.repo import SqlEventInbox, SqlLedger, SqlMeteringSink
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.agents.contract import ScheduleTrigger
from nuvaryn.agents.registry import executor_instance, load_registry
from nuvaryn.agents.runner import AgentRunner
from nuvaryn.api.app import create_app
from nuvaryn.governance.executor_loop import ExecutorLoop
from nuvaryn.governance.ports import ExecutorAdapter
from nuvaryn.ingestion.dispatcher import Dispatcher, DispatchPolicy, work_item_rules
from nuvaryn.ingestion.scheduler import Scheduler
from nuvaryn.orchestration.housekeeping import catch_up, expire_approvals, prune
from nuvaryn.orchestration.run_loop import RunLoop
from nuvaryn.orchestration.worker import SingletonLease, Worker
from nuvaryn.routing.domain.pricing import Price
from nuvaryn.routing.embedder import MeteredEmbedder
from nuvaryn.routing.guard_capability import RunSentinel
from nuvaryn.routing.metering import MeteredModel, OfflineRefusal, RunMeter
from nuvaryn.routing.ports import Embedder
from nuvaryn.routing.prices import SnapshotPriceBook
from nuvaryn.routing.roles import ResolvedRole, chain_model, resolve_chain
from nuvaryn.routing.telemetry import exporter_from_settings
from nuvaryn.runtime.clock import SystemClock
from nuvaryn.settings import Settings
from nuvaryn.settings.models import ModelEntry


def sqlite_file(settings: Settings, root: Path) -> Path | None:
    """Ledger file of an embedded database, relative paths resolved against the project root."""
    url = make_url(settings.database.url)
    if url.get_backend_name() != "sqlite" or url.database in (None, "", ":memory:"):
        return None
    path = Path(url.database)
    return path if path.is_absolute() else (root / path).resolve()


def ledger_engine(settings: Settings, root: Path) -> AsyncEngine:
    if (path := sqlite_file(settings, root)) is not None:
        url = make_url(settings.database.url).set(database=str(path))
        return create_sqlite_engine(url.render_as_string(hide_password=False))
    return create_postgres_engine(settings.database.url, settings.database.password)


_log = logging.getLogger(__name__)
_DEV_PORTS = 10  # `nvrn dev` tries api.port and the next nine
_IN_USE = {errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", errno.EADDRINUSE)}


class ApiPortInUse(RuntimeError):
    """Other processes listen on `api.host` at every port tried. The CLI exits 6."""

    def __init__(self, host: str, ports: str) -> None:
        super().__init__(f"{host}:{ports} already in use: stop the other process or set api.port")


class PendingMigrations(RuntimeError):
    """Framework schema behind the installed package. The CLI exits 5."""

    def __init__(self, revisions: list[str]) -> None:
        super().__init__(
            f"framework migrations are pending ({', '.join(revisions)}): run nvrn migrate"
        )
        self.revisions = revisions


async def require_current_schema(engine: AsyncEngine) -> None:
    """Startup guard for every runtime process: refuse to run on an outdated ledger schema."""
    if pending := await pending_revisions(engine):
        raise PendingMigrations(pending)


def _provider(entry: ModelEntry, settings: Settings) -> Any:
    """The upstream provider of a chain entry, its key from settings, never from source.

    Provider classes take `api_key` and `base_url` (pydantic-ai 2.81.0 `providers/openai.py`,
    `anthropic.py`, `google.py`). `openai_compatible` is the OpenAI provider on `base_url`.
    """
    compatible = entry.provider == "openai_compatible"
    options: dict[str, Any] = {}
    if (configured := settings.providers.get(entry.provider)) and configured.api_key:
        options["api_key"] = configured.api_key
    elif compatible:
        # keyless local servers: an explicit placeholder so the client never reads OPENAI_API_KEY
        options["api_key"] = "not-set"
    if entry.base_url:
        options["base_url"] = entry.base_url
    return infer_provider_class("openai" if compatible else entry.provider)(**options)


def provider_model(entry: ModelEntry, settings: Settings) -> Model:
    """The upstream model of a chain entry. `openai_compatible` uses the Chat Completions model
    (`openai-chat:`, 2.81.0 `models/__init__.py` `infer_model`): compatible servers do not
    implement the Responses API that `openai:` selects.
    """
    provider = _provider(entry, settings)
    kind = "openai-chat" if entry.provider == "openai_compatible" else entry.provider
    return infer_model(f"{kind}:{entry.model}", provider_factory=lambda _: provider)


def provider_embedding_model(entry: ModelEntry, settings: Settings) -> EmbeddingModel:
    """The upstream embedding model of a chain entry (2.81.0 `embeddings/__init__.py`
    `infer_embedding_model`, which has no chat/responses split for `openai`)."""
    provider = _provider(entry, settings)
    kind = "openai" if entry.provider == "openai_compatible" else entry.provider
    return infer_embedding_model(f"{kind}:{entry.model}", provider_factory=lambda _: provider)


def _refusing(route: ResolvedRole) -> Model:
    def refuse(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        entry = route.entry
        raise OfflineRefusal(f"models.offline is set, refusing {entry.provider}:{entry.model}")

    return FunctionModel(refuse)


def role_models(settings: Settings, *, stand_in: bool = False) -> dict[str, Model]:
    """Every model role, each chain entry metered with the price snapshot and fallback price.

    Under `models.offline` with STAND_IN (the test profile) each entry is a pydantic-ai
    `TestModel` (2.81.0 `models/test.py`): it answers with schema-valid output, so `nvrn dev`
    under the test profile runs end to end. Offline under any other profile every request is
    refused with `OfflineRefusal`. Neither builds a provider.
    """
    prices = SnapshotPriceBook(settings.models.prices)
    fp = settings.budget.fallback_price
    fallback = Price(fp.input_per_mtok, fp.output_per_mtok) if fp else None

    def metered(route: ResolvedRole) -> Model:
        # offline: never reaches a provider and needs neither key nor extra
        if not settings.models.offline:
            upstream = provider_model(route.entry, settings)
        else:
            upstream = TestModel() if stand_in else _refusing(route)
        return MeteredModel(
            upstream,
            route=route,
            prices=prices,
            fallback=fallback,
            offline=settings.models.offline,
        )

    return {
        role: chain_model(resolve_chain(settings.models, role), metered)
        for role in settings.models.roles
    }


def role_embedder(settings: Settings, *, stand_in: bool = False) -> Callable[[RunMeter], Embedder]:
    """A factory of run-bound metered embedders over every embedding role.

    Offline, STAND_IN gives deterministic `TestEmbeddingModel`s. Offline otherwise every entry is
    wrapped, so it is no `TestEmbeddingModel` and `MeteredEmbedder` refuses it.
    """
    prices = SnapshotPriceBook(settings.models.prices)
    fp = settings.budget.fallback_price
    fallback = Price(fp.input_per_mtok, fp.output_per_mtok) if fp else None

    def upstream(route: ResolvedRole) -> EmbeddingModel:
        if not settings.models.offline:
            return provider_embedding_model(route.entry, settings)
        test = TestEmbeddingModel(route.entry.model)
        return test if stand_in else WrapperEmbeddingModel(test)

    models = {
        role: [upstream(route) for route in resolve_chain(settings.models, role, embedding=True)]
        for role in settings.models.embedding_roles
    }

    def bound(meter: RunMeter) -> Embedder:
        return MeteredEmbedder(
            models,
            settings.models,
            prices=prices,
            fallback=fallback,
            offline=settings.models.offline,
            meter=meter,
        )

    return bound


class _EmbeddedServer(uvicorn.Server):
    """uvicorn without its own signal handlers: `nvrn dev` owns SIGINT/SIGTERM and sets `stop`."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


def _listen(host: str, port: int) -> socket.socket | None:
    """A socket bound to HOST:PORT for uvicorn, None when another process holds the port."""
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
    if os.name == "posix":  # on Windows the option lets a second process share a bound port
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError as exc:
        sock.close()
        if exc.errno in _IN_USE:
            return None
        raise
    return sock


def _bind(host: str, port: int, *, tries: int = 1) -> socket.socket:
    """Bind before any task starts, so a taken port ends the process before the worker runs.

    With TRIES above one the next free port is taken instead, for local development.
    """
    last = min(port + tries, 65536) - 1
    shown = f"[{host}]" if ":" in host else host
    for candidate in range(port, last + 1):
        if (sock := _listen(host, candidate)) is not None:
            if candidate == port:
                _log.info("API listening on http://%s:%d", shown, candidate)
            else:
                _log.warning(
                    "%s:%d is in use, the API listens on http://%s:%d instead",
                    shown,
                    port,
                    shown,
                    candidate,
                )
            return sock
    raise ApiPortInUse(shown, str(port) if last == port else f"{port}-{last}")


async def _serve_api(server: uvicorn.Server, sock: socket.socket, stop: anyio.Event) -> None:
    async with anyio.create_task_group() as tg:
        tg.start_soon(server.serve, [sock])
        await stop.wait()
        server.should_exit = True


@contextlib.asynccontextmanager
async def _ledger(settings: Settings, root: Path) -> AsyncGenerator[SqlLedger]:
    """Process start of every serving role: hooks first, so no committed fact goes unseen."""
    hooks.configure(settings.hooks.module, timeout_s=settings.hooks.timeout_s)
    engine = ledger_engine(settings, root)
    try:
        await require_current_schema(engine)
        yield SqlLedger(
            engine,
            SystemClock(),
            work_item_rules=work_item_rules(settings),
            budget_timezone=settings.budget.timezone,
        )
    finally:
        await engine.dispose()


def _worker(
    settings: Settings, ledger: SqlLedger, clock: SystemClock, role: str, *, stand_in: bool
) -> Worker:
    """Dispatcher, housekeeping, run and execution slots. On SQLite behind the singleton lease."""
    registry = load_registry(settings)
    worker_id = f"{role}:{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    runner = AgentRunner(
        registry,
        role_models(settings, stand_in=stand_in),
        sink=SqlMeteringSink(ledger),
        guard=RunSentinel,
        read_clients=read_clients(settings),
        settings=settings,
        embedder=role_embedder(settings, stand_in=stand_in),
    )
    executors: dict[str, dict[str, ExecutorAdapter[Any]]] = {
        name: {t: executor_instance(e, settings) for t, e in reg.executors.items()}
        for name, reg in registry.items()
    }
    dispatcher = Dispatcher(
        ledger,
        {name: reg.contract for name, reg in registry.items()},
        clock,
        f"dispatcher:{worker_id}",
        policy=DispatchPolicy.from_settings(settings),
        guards={name: reg.guard for name, reg in registry.items()},
    )

    next_prune = clock.now()

    async def housekeeping() -> bool:
        nonlocal next_prune
        dispatched = await dispatcher.dispatch_pending(settings.dispatch.batch_size)
        expired = await expire_approvals(ledger, clock.now(), settings.approvals)
        caught_up = await catch_up(ledger)
        if clock.now() >= next_prune:  # retention scans whole tables: once per interval_s
            next_prune = clock.now() + settings.housekeeping.interval_s * 1_000_000
            await prune(ledger, clock.now(), settings.retention.days)
        return bool(dispatched or expired or caught_up)

    singleton = (
        SingletonLease(ledger, clock, worker_id, settings.worker)
        if ledger.dialect == "sqlite"
        else None
    )
    return Worker(
        settings.worker,
        run_step=RunLoop(
            ledger,
            clock,
            runner,
            worker_id=worker_id,
            settings=settings,
            telemetry=exporter_from_settings(settings),
        ).run_once,
        execution_step=ExecutorLoop(
            ledger, clock, executors, worker_id=worker_id, settings=settings
        ).run_once,
        housekeeping_step=housekeeping,
        housekeeping_s=settings.dispatch.poll_interval_s,
        singleton=singleton,
    )


def _scheduler(settings: Settings, ledger: SqlLedger, clock: SystemClock) -> Scheduler:
    schedules = [
        trigger
        for reg in load_registry(settings).values()
        for trigger in reg.contract.triggers
        if isinstance(trigger, ScheduleTrigger)
    ]
    return Scheduler(SqlEventInbox(ledger, clock), schedules, clock)


def _api(settings: Settings, ledger: SqlLedger, clock: SystemClock) -> uvicorn.Server:
    return _EmbeddedServer(
        uvicorn.Config(
            create_app(settings, ledger, clock),
            host=settings.api.host,
            port=settings.api.port,
            log_config=None,
        )
    )


async def serve_api(settings: Settings, root: Path, stop: anyio.Event) -> None:
    """`nvrn serve`: the HTTP API only."""
    async with _ledger(settings, root) as ledger:
        server = _api(settings, ledger, SystemClock())
        with _bind(settings.api.host, settings.api.port) as sock:
            await _serve_api(server, sock, stop)


async def serve_worker(
    settings: Settings, root: Path, stop: anyio.Event, *, stand_in: bool = False
) -> None:
    """`nvrn worker`: dispatcher, housekeeping, runs and executions."""
    async with _ledger(settings, root) as ledger:
        await _worker(settings, ledger, SystemClock(), "worker", stand_in=stand_in).serve(stop)


async def serve_scheduler(settings: Settings, root: Path, stop: anyio.Event) -> None:
    """`nvrn scheduler`: schedule triggers into the inbox, nothing else."""
    async with _ledger(settings, root) as ledger:
        await _scheduler(settings, ledger, SystemClock()).serve(stop)


async def serve_dev(
    settings: Settings, root: Path, stop: anyio.Event, *, stand_in: bool = False
) -> None:
    """`nvrn dev`: API, scheduler and worker in this process until `stop`."""
    async with _ledger(settings, root) as ledger:
        clock = SystemClock()
        worker = _worker(settings, ledger, clock, "dev", stand_in=stand_in)
        server = _api(settings, ledger, clock)
        with _bind(settings.api.host, settings.api.port, tries=_DEV_PORTS) as sock:
            async with anyio.create_task_group() as tg:
                await tg.start(worker.serve, stop)
                tg.start_soon(_serve_api, server, sock, stop)
                tg.start_soon(_scheduler(settings, ledger, clock).serve, stop)
