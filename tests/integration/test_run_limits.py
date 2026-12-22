"""Per-run limits stop a run as `failed_limit` with its partial cost booked."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, cast

import anyio
import pytest
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RequestUsage, UsageLimits
from sqlalchemy import select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlLedger, SqlMeteringSink
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.agents.contract import AgentContract, Plan, RunLimits
from nuvaryn.agents.registry import AgentRegistration
from nuvaryn.agents.runner import AgentRunner, usage_limits
from nuvaryn.orchestration.ports import AgentOutcome, AttemptOutcome, NewRun, RunResult
from nuvaryn.orchestration.run_loop import RunLoop
from nuvaryn.routing.domain.pricing import Price
from nuvaryn.routing.guard_capability import RunSentinel
from nuvaryn.routing.metering import MeteredModel
from nuvaryn.routing.roles import resolve_role
from nuvaryn.runtime.logging import JsonFormatter
from nuvaryn.settings.models import ModelsSettings, Settings
from nuvaryn.testing.clock import ControllableClock

T0 = 1_800_000_000_000_000
MODELS = ModelsSettings.model_validate(
    {"roles": {"default": {"chain": [{"provider": "openai", "model": "fn"}]}}}
)
PRICE = Price(input_per_mtok=Decimal(1), output_per_mtok=Decimal(2))
LIMITS: dict[str, Any] = {
    "max_requests": 10,
    "max_tool_calls": 10,
    "max_input_tokens": 100_000,
    "max_output_tokens": 10_000,
    "max_output_tokens_per_request": 1_000,
    "max_wall_time_s": 30,
    "worst_case_usd": "1",
}


class Note(BaseModel):
    text: str


class NoteAction(BaseModel):
    type: Literal["note"]
    params: Note


class NotePlan(Plan):
    actions: list[NoteAction]


def _deps(read_clients: object, settings: object) -> None:
    return None


def _contract(**limits: Any) -> AgentContract:
    return AgentContract.model_validate(
        {
            "schema_version": 1,
            "name": "limited",
            "version": "1",
            "agent": "x:agent",
            "plan_schema": "x:NotePlan",
            "deps_factory": "x:make_deps",
            "model_role": "default",
            "triggers": [{"kind": "manual"}],
            "work_key": "limited:{source_instance}",
            "limits": LIMITS | limits,
            "actions": [{"type": "note", "params_schema": "x:Note", "executor": "x:E"}],
            "approval": "required",
            "reads": [],
        }
    )


type Answer = Callable[[list[ModelMessage], AgentInfo], Any]


def _agent(answer: Answer, model_settings: ModelSettings | None = None) -> Agent[None, NotePlan]:
    agent = Agent(
        FunctionModel(answer, model_name="fn"), output_type=NotePlan, model_settings=model_settings
    )

    @agent.tool_plain
    def look() -> str:  # pyright: ignore[reportUnusedFunction]
        return "nothing new"

    return agent


def _tool_forever(input_tokens: int = 10) -> Answer:
    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        ceiling = (info.model_settings or {}).get("max_tokens", 10)
        return ModelResponse(
            parts=[ToolCallPart("look", {})],
            usage=RequestUsage(input_tokens=input_tokens, output_tokens=ceiling),
        )

    return answer


def _finish(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    return ModelResponse(
        parts=[ToolCallPart("final_result", {"conclusion": "nothing to do", "actions": []})],
        usage=RequestUsage(input_tokens=10, output_tokens=5),
    )


async def _slow(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    await anyio.sleep(5)
    return _finish(messages, info)


@pytest.fixture
async def ledger(tmp_path: Path) -> AsyncIterator[SqlLedger]:
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{tmp_path / 'ledger.db'}")
    await upgrade_head(engine)
    yield SqlLedger(engine, ControllableClock(T0))
    await engine.dispose()


async def _queue(ledger: SqlLedger, contract: AgentContract, key: str = "manual") -> int:
    async with ledger.transaction() as session:
        event_id = (
            await session.connection.execute(
                s.trigger_events.insert()
                .values(
                    source="manual",
                    source_instance="manual",
                    delivery_id=f"d-{key}",
                    event_type="manual",
                    event_time=T0,
                    received_at=T0,
                    target_agent=contract.name,
                    payload={"key": "k"},
                    state="dispatched",
                    outcome_reason="new",
                    outcome_at=T0,
                    trace_id="trace-1",
                )
                .returning(s.trigger_events.c.id)
            )
        ).scalar_one()
        item = await session.upsert_work_item(contract.name, f"limited:{key}")
        version = await session.bump_pending_version(item.id)
        run_id = await session.create_run(
            NewRun(
                work_item_id=item.id,
                agent_name=contract.name,
                contract_hash="sha256:c",
                contract_version=contract.version,
                worst_case_nanos=1_000_000_000,
                max_attempts=contract.limits.max_attempts,
                not_before=T0,
                trace_id="trace-1",
                actor="dispatcher:test",
            )
        )
        assert run_id is not None
        await session.record_agent_outcome(
            AgentOutcome(
                event_id,
                contract.name,
                item.work_key,
                item.id,
                version,
                "dispatched",
                "new",
                run_id,
            )
        )
        return run_id


def _loop(
    ledger: SqlLedger,
    contract: AgentContract,
    answer: Answer,
    clock: ControllableClock | None = None,
    price: Price | None = PRICE,
    models: ModelsSettings = MODELS,
    model_settings: ModelSettings | None = None,
) -> RunLoop:
    registration = AgentRegistration(
        contract=contract,
        agent=_agent(answer, model_settings),
        plan_schema=NotePlan,
        deps_factory=_deps,
        guard=None,
        executors={},
    )

    class _Prices:
        version = "test"

        def price(self, provider: str, model: str) -> Price | None:
            return price

    route = resolve_role(models, "default")
    metered = MeteredModel(
        registration.agent.model,  # pyright: ignore[reportArgumentType]
        route=route,
        prices=_Prices(),
        fallback=None,
        offline=True,
    )
    settings = Settings.model_validate({"budget": {"daily_cap_usd": "5"}, "models": models})
    runner = AgentRunner(
        {contract.name: registration},
        {"default": metered},
        sink=SqlMeteringSink(ledger),
        guard=RunSentinel,
        read_clients={},
        settings=settings,
    )
    clock = clock or ControllableClock(T0)
    return RunLoop(ledger, clock, runner, worker_id="w-1", settings=settings)


async def _end(ledger: SqlLedger) -> tuple[str, str | None, int, str]:
    async with ledger.engine.connect() as conn:
        run = (await conn.execute(select(s.runs.c.state, s.runs.c.failure_reason))).one()
        spent = (await conn.execute(select(s.budget_days.c.spent_nanos))).scalar_one()
        reservation = (await conn.execute(select(s.budget_reservations.c.state))).scalar_one()
    return run.state, run.failure_reason, spent, reservation


@pytest.mark.parametrize(
    ("limits", "answer", "reason"),
    [
        ({"max_requests": 2}, _tool_forever(), "usage_limit:max_requests"),
        ({"max_tool_calls": 1}, _tool_forever(), "usage_limit:max_tool_calls"),
        ({"max_input_tokens": 50}, _tool_forever(input_tokens=60), "usage_limit:max_input_tokens"),
        (
            {"max_output_tokens": 150, "max_output_tokens_per_request": 100},
            _tool_forever(),
            "usage_limit:max_output_tokens",
        ),
        ({"max_wall_time_s": 1}, _slow, "usage_limit:max_wall_time_s"),
    ],
)
async def test_each_limit_ends_the_run_as_failed_limit_with_partial_cost(
    ledger: SqlLedger, limits: dict[str, Any], answer: Answer, reason: str
) -> None:
    contract = _contract(**limits)
    run_id = await _queue(ledger, contract)

    assert await _loop(ledger, contract, answer).run_once() == run_id

    state, failure, spent, reservation = await _end(ledger)
    assert (state, failure, reservation) == ("failed_limit", reason, "settled")
    assert spent > 0  # partial cost, open records at worst case


async def test_an_unpriced_model_is_refused_before_sending_as_metering_refused(
    ledger: SqlLedger,
) -> None:
    contract = _contract()
    await _queue(ledger, contract)

    await _loop(ledger, contract, _finish, price=None).run_once()

    assert await _end(ledger) == ("failed_limit", "metering_refused", 0, "settled")


async def test_a_request_above_the_remaining_reservation_is_not_sent_and_fails_the_run(
    ledger: SqlLedger,
) -> None:
    sent: list[int] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        sent.append(1)
        return _finish(messages, info)

    contract = _contract()
    await _queue(ledger, contract)  # reserves $1
    expensive = Price(input_per_mtok=Decimal(1), output_per_mtok=Decimal(2000))  # 1000 out = $2

    await _loop(ledger, contract, answer, price=expensive).run_once()

    assert await _end(ledger) == ("failed_limit", "metering_refused", 0, "settled")
    assert sent == []


async def test_an_unenforceable_ceiling_fails_the_run_naming_provider_and_model_unsent(
    ledger: SqlLedger,
) -> None:
    sent: list[int] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        sent.append(1)
        return _finish(messages, info)

    contract = _contract()
    await _queue(ledger, contract)
    compatible = ModelsSettings.model_validate(
        {
            "roles": {
                "default": {
                    "chain": [
                        {"provider": "openai_compatible", "model": "q-1", "base_url": "http://q"}
                    ]
                }
            }
        }
    )

    await _loop(
        ledger,
        contract,
        answer,
        models=compatible,
        model_settings={"thinking": True},  # reasoning the provider does not attest a bound for
    ).run_once()

    state, failure, spent, reservation = await _end(ledger)
    assert (state, spent, reservation, sent) == ("failed", 0, "settled", [])
    assert failure is not None
    assert failure.startswith("ceiling_unenforceable")
    assert "openai_compatible:q-1" in failure  # spec Edge Cases: names provider and model


async def test_a_run_without_actions_completes_and_keeps_its_transcript(ledger: SqlLedger) -> None:
    contract = _contract()
    run_id = await _queue(ledger, contract)

    assert await _loop(ledger, contract, _finish).run_once() == run_id

    state, failure, spent, reservation = await _end(ledger)
    assert (state, failure, reservation) == ("completed_noop", None, "settled")
    assert spent == 20_000  # (10 in x $1 + 5 out x $2) per Mtok
    async with ledger.engine.connect() as conn:
        messages = (await conn.execute(select(s.run_transcripts.c.messages))).scalar_one()
        trace = (await conn.execute(select(s.runs.c.trace_id))).scalar_one()
    assert messages
    assert "UNTRUSTED" in str(messages[0])
    assert trace == "trace-1"


async def test_run_once_returns_none_without_a_claimable_run(ledger: SqlLedger) -> None:
    contract = _contract()
    assert await _loop(ledger, contract, _finish).run_once() is None


def test_contract_limits_map_to_upstream_usage_limits() -> None:
    limits = RunLimits.model_validate(LIMITS)
    assert usage_limits(limits) == UsageLimits(
        request_limit=10,
        tool_calls_limit=10,
        input_tokens_limit=100_000,
        output_tokens_limit=10_000,
    )


async def _until(check: Callable[[], Any]) -> None:
    with anyio.fail_after(5):
        while not await check():  # noqa: ASYNC110 - polls the ledger, no event to wait on
            await anyio.sleep(0.01)


async def test_heartbeat_renews_the_lease_and_a_lost_claim_cancels_the_attempt(
    ledger: SqlLedger,
) -> None:
    contract = _contract()
    run_id = await _queue(ledger, contract)
    clock = ControllableClock(T0)
    started, gate = anyio.Event(), anyio.Event()

    async def blocked(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        started.set()
        await gate.wait()
        return _finish(messages, info)

    async def lease() -> int:
        async with ledger.engine.connect() as conn:
            return (await conn.execute(select(s.runs.c.lease_expires_at))).scalar_one()

    done: list[int | None] = []
    loop = _loop(ledger, contract, blocked, clock)

    async def go() -> None:
        done.append(await loop.run_once())

    with anyio.fail_after(5):  # a heartbeat that does not cancel would block forever
        async with anyio.create_task_group() as tg:
            tg.start_soon(go)
            await started.wait()
            await clock.advance(20)  # worker.heartbeat_s default
            renewed = T0 + (20 + 120) * 1_000_000

            async def is_renewed() -> bool:
                return await lease() == renewed

            await _until(is_renewed)
            async with ledger.engine.begin() as conn:  # another worker took the run over
                await conn.execute(s.runs.update().values(fencing_token=s.runs.c.fencing_token + 1))
            await clock.advance(20)

    assert done == [run_id]
    async with ledger.engine.connect() as conn:
        state = (await conn.execute(select(s.runs.c.state))).scalar_one()
        reservation = (await conn.execute(select(s.budget_reservations.c.state))).scalar_one()
    assert (state, reservation) == ("running", "held")  # no run end: recovery settles it


async def test_a_log_entry_inside_the_agent_step_carries_run_and_trace_id(
    ledger: SqlLedger,
) -> None:
    """Every entry emitted during a run, including inside the model call."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("nuvaryn.test.agent_step")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        logger.info("inside the agent step")
        return _finish(messages, info)

    contract = _contract()
    run_id = await _queue(ledger, contract)
    try:
        await _loop(ledger, contract, answer).run_once()
    finally:
        logger.removeHandler(handler)

    entry = json.loads(stream.getvalue().splitlines()[0])
    assert (entry["run_id"], entry["trace_id"]) == (run_id, "trace-1")


class _Flaky:
    """The ledger, whose transactions fail while `down`."""

    def __init__(self, ledger: SqlLedger) -> None:
        self._ledger = ledger
        self.down = False

    def transaction(self) -> Any:
        if self.down:
            raise ConnectionError("database restarting")
        return self._ledger.transaction()


@pytest.mark.parametrize(("outage_s", "state"), [(60, "completed_noop"), (200, "running")])
async def test_a_heartbeat_outage_costs_the_attempt_only_past_the_lease(
    ledger: SqlLedger, outage_s: int, state: str
) -> None:
    clock = ControllableClock(T0)
    flaky = _Flaky(ledger)
    started = anyio.Event()
    finish = anyio.Event()

    class Runner:
        async def run(self, claimed: Any) -> AttemptOutcome:
            started.set()
            await finish.wait()
            return AttemptOutcome(RunResult("completed_noop", claimed.attempt_no), b"[]")

    settings = Settings.model_validate({"budget": {"daily_cap_usd": "5"}})
    loop = RunLoop(cast(Any, flaky), clock, Runner(), worker_id="w", settings=settings)
    await _queue(ledger, _contract())

    with anyio.fail_after(10):
        async with anyio.create_task_group() as tg:
            tg.start_soon(loop.run_once)
            await started.wait()
            flaky.down = True
            for _ in range(outage_s // 20):
                await anyio.sleep(0.01)
                await clock.advance(20)
            await anyio.sleep(0.01)
            flaky.down = False
            finish.set()

    async with ledger.engine.connect() as conn:
        assert (await conn.execute(select(s.runs.c.state))).scalar_one() == state


class _FailsOnce:
    """A ledger whose session loses the connection once, on the write METHOD."""

    def __init__(self, ledger: SqlLedger, method: str) -> None:
        self._ledger = ledger
        self._method = method
        self.failed = False

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[Any]:
        async with self._ledger.transaction() as session:
            if not self.failed:

                async def lost(*args: Any, **kwargs: Any) -> Any:
                    self.failed = True
                    raise ConnectionError("server closed the connection")

                setattr(session, self._method, lost)
            yield session


async def test_a_ledger_error_at_the_run_end_does_not_repeat_the_paid_agent_step(
    ledger: SqlLedger,
) -> None:
    contract = _contract()
    await _queue(ledger, contract)
    loop = _loop(ledger, contract, _finish)
    flaky = _FailsOnce(ledger, "write_run_result")
    loop._ledger = cast(Any, flaky)  # pyright: ignore[reportPrivateUsage]

    assert await loop.run_once() is not None

    assert flaky.failed
    assert (await _end(ledger))[0] == "completed_noop"


@pytest.mark.parametrize("method", ["open_call_record", "close_call_record"])
async def test_a_ledger_error_while_metering_does_not_fail_the_run(
    ledger: SqlLedger, method: str
) -> None:
    contract = _contract()
    await _queue(ledger, contract)
    loop = _loop(ledger, contract, _finish)
    flaky = _FailsOnce(ledger, method)
    cast(Any, loop)._runner._sink = SqlMeteringSink(cast(Any, flaky))

    assert await loop.run_once() is not None

    assert flaky.failed
    assert (await _end(ledger))[:2] == ("completed_noop", None)


class Loose(BaseModel):
    value: float | str


class LooseAction(BaseModel):
    type: Literal["note"]
    params: Loose


class LoosePlan(Plan):
    actions: list[LooseAction]


@pytest.mark.parametrize("text", ["NaN", '"cut \\ud83d"'])
async def test_a_plan_without_a_canonical_form_fails_once(ledger: SqlLedger, text: str) -> None:
    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        args = {
            "conclusion": "c",
            "actions": [{"type": "note", "params": {"value": json.loads(text)}}],
        }
        return ModelResponse(
            parts=[ToolCallPart("final_result", args)],
            usage=RequestUsage(input_tokens=10, output_tokens=5),
        )

    contract = _contract()
    await _queue(ledger, contract)
    loop = _loop(ledger, contract, answer)
    runner = cast(Any, loop)._runner
    registration = runner._registrations[contract.name]
    runner._registrations[contract.name] = replace(
        registration,
        plan_schema=LoosePlan,
        agent=Agent(registration.agent.model, output_type=LoosePlan),
    )

    assert await loop.run_once() is not None

    assert (await _end(ledger))[:2] == ("failed", "output_validation")
