"""In-process runtime for tests.

Dispatcher, housekeeping, worker and executor run one step at a time on the injected clock, so a
test drives leases, budget days and approval expiry with `await clock.advance(...)`.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, Literal

from pydantic_ai.embeddings.test import TestEmbeddingModel
from pydantic_ai.models import Model
from pydantic_ai.models.function import FunctionDef, FunctionModel
from pydantic_ai.models.test import TestModel

from nuvaryn.adapters.github.read_client import read_clients
from nuvaryn.adapters.ledger.repo import SqlEventInbox, SqlLedger, SqlMeteringSink
from nuvaryn.agents.ports import ScheduleTrigger
from nuvaryn.agents.registry import AgentRegistration, executor_instance
from nuvaryn.agents.runner import AgentRunner
from nuvaryn.governance.domain.execution_policy import EffectClass
from nuvaryn.governance.executor_loop import ExecutorLoop
from nuvaryn.governance.ports import DeciderIdentity, ExecutorAdapter
from nuvaryn.governance.service import LedgerApprovalService
from nuvaryn.ingestion.dispatcher import Dispatcher, DispatchPolicy
from nuvaryn.ingestion.domain.events import IncomingEvent, Stored
from nuvaryn.ingestion.domain.schedule import latest_due_tick
from nuvaryn.ingestion.scheduler import Scheduler
from nuvaryn.orchestration.housekeeping import catch_up, expire_approvals
from nuvaryn.orchestration.run_loop import RunLoop
from nuvaryn.routing.domain.pricing import Price
from nuvaryn.routing.embedder import MeteredEmbedder
from nuvaryn.routing.guard_capability import RunSentinel
from nuvaryn.routing.metering import MeteredModel, RunMeter
from nuvaryn.routing.ports import Embedder, PriceBook, TelemetryExporter
from nuvaryn.routing.roles import resolve_chain, resolve_role
from nuvaryn.settings import Settings
from nuvaryn.settings.models import ModelsSettings
from nuvaryn.testing.clock import ControllableClock

TEST_PRICE = Price(input_per_mtok=Decimal(1), output_per_mtok=Decimal(2))


class TestPrices:
    """Every model costs `TEST_PRICE`."""

    __test__ = False  # not a pytest test class
    version = "test-prices"

    def price(self, provider: str, model: str) -> Price | None:
        return TEST_PRICE


def make_fake_model(
    settings: Settings,
    function: FunctionDef | None = None,
    *,
    role: str = "default",
    **test_model: Any,
) -> MeteredModel:
    """A metered offline model for `role`: `FunctionModel(function)`, else `TestModel(**kwargs)`."""
    wrapped = FunctionModel(function) if function is not None else TestModel(**test_model)
    return MeteredModel(
        wrapped,
        route=resolve_role(settings.models, role),
        prices=TestPrices(),
        fallback=None,
        offline=settings.models.offline,
    )


def make_fake_embedder(
    models: ModelsSettings,
    meter: RunMeter,
    *,
    dimensions: int = 8,
    prices: PriceBook | None = None,
) -> Embedder:
    """A deterministic embedder for every embedding role, metered like the real one."""
    return MeteredEmbedder(
        {
            role: [
                TestEmbeddingModel(route.entry.model, dimensions=dimensions)
                for route in resolve_chain(models, role, embedding=True)
            ]
            for role in models.embedding_roles
        },
        models,
        prices=prices or TestPrices(),
        fallback=None,
        offline=models.offline,
        meter=meter,
    )


class Runtime:
    """`await runtime.drain()` runs until nothing is claimable at the current clock time.

    `models` (role -> model), `executors` (agent -> action type -> adapter) and `read_clients`
    may be replaced per test, for example with `fake_model(...)` and `mock_executor(...)`.
    """

    def __init__(
        self,
        ledger: SqlLedger,
        clock: ControllableClock,
        settings: Settings,
        registry: Mapping[str, AgentRegistration],
        models: Mapping[str, Model],
    ) -> None:
        self.ledger = ledger
        self.clock = clock
        self.settings = settings
        self.registry = registry
        self.models: dict[str, Model] = dict(models)
        self._started = clock.now()
        self.telemetry: TelemetryExporter | None = None  # e.g. a span recorder
        self.embedder: Callable[[RunMeter], Embedder] = lambda meter: make_fake_embedder(
            settings.models, meter
        )
        # integration -> read client, handed to each deps factory, e.g. over a FakeGitHub
        self.read_clients: dict[str, object] = dict(read_clients(settings))
        self.executors: dict[str, dict[str, ExecutorAdapter[Any]]] = {
            name: {t: executor_instance(e, settings) for t, e in reg.executors.items()}
            for name, reg in registry.items()
        }

    async def dispatch(self, agent: str, payload: Mapping[str, Any] | None = None) -> int:
        """Store a manual trigger event, as `nvrn dispatch` does (`payload["key"]` picks the work
        item). Its event id."""
        event = IncomingEvent(
            source="manual",
            source_instance="test",
            delivery_id=uuid.uuid4().hex,
            event_type="manual",
            actor=None,
            event_time=self.clock.now(),
            payload=dict(payload or {}),
            target_agent=agent,
            trace_id=uuid.uuid4().hex,
        )
        stored = await SqlEventInbox(self.ledger, self.clock).store(event)
        if not isinstance(stored, Stored):  # a fresh delivery id is never a duplicate
            raise RuntimeError(f"event stored as {stored!r}")
        return stored.id

    async def decide(
        self, approval_id: int, decision: Literal["approve", "reject"] = "approve"
    ) -> None:
        """Decide an approval on its stored plan hash, as an operator would."""
        async with self.ledger.reader() as reader:
            plan_hash = (await reader.get_approval(approval_id)).plan_hash
        await self._service().decide(
            approval_id, decision, plan_hash, DeciderIdentity("cli", "test"), None
        )

    async def step(self) -> bool:
        """One pass of scheduler, dispatcher, approval sweep, worker and executor. Whether any did
        work."""
        contracts = {name: reg.contract for name, reg in self.registry.items()}
        now = self.clock.now()
        # Only ticks due after the runtime started, so a schedule fires when a test advances the
        # clock, never as a start-up catch-up in a test about something else.
        schedules = [
            t
            for c in contracts.values()
            for t in c.triggers
            if isinstance(t, ScheduleTrigger)
            and latest_due_tick(t.cron, t.timezone, now) > self._started
        ]
        await Scheduler(SqlEventInbox(self.ledger, self.clock), schedules, self.clock).tick_once()
        dispatched = await Dispatcher(
            self.ledger,
            contracts,
            self.clock,
            "dispatcher:test",
            policy=DispatchPolicy.from_settings(self.settings),
            guards={name: reg.guard for name, reg in self.registry.items()},
        ).dispatch_pending(self.settings.dispatch.batch_size)
        expired = await expire_approvals(self.ledger, self.clock.now(), self.settings.approvals)
        caught_up = await catch_up(self.ledger)
        ran = await self._run_loop().run_once()
        executed = await self._executor_loop().run_once()
        return bool(dispatched or expired or caught_up) or ran is not None or executed is not None

    async def drain(self, max_steps: int = 1000) -> None:
        for _ in range(max_steps):
            if not await self.step():
                return
        raise RuntimeError(f"runtime still busy after {max_steps} steps")

    def _service(self) -> LedgerApprovalService:
        classes: dict[str, dict[str, EffectClass]] = {
            name: {a.type: a.effect_class for a in reg.contract.actions}
            for name, reg in self.registry.items()
        }
        return LedgerApprovalService(
            self.ledger, self.clock, classes, max_attempts=self.settings.executor.max_attempts
        )

    def _run_loop(self) -> RunLoop:
        runner = AgentRunner(
            self.registry,
            self.models,
            sink=SqlMeteringSink(self.ledger),
            guard=RunSentinel,
            read_clients=self.read_clients,
            settings=self.settings,
            embedder=self.embedder,
        )
        return RunLoop(
            self.ledger,
            self.clock,
            runner,
            worker_id="test-worker",
            settings=self.settings,
            telemetry=self.telemetry,
        )

    def _executor_loop(self) -> ExecutorLoop:
        return ExecutorLoop(
            self.ledger,
            self.clock,
            self.executors,
            worker_id="test-executor",
            settings=self.settings,
        )
