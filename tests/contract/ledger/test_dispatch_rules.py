"""Dispatch rules on every ledger backend: event outcome, self drop, guards, cap, cooldown,
coalescing follow-up and catch-up."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlEventInbox, SqlLedger, SqlLedgerSession
from nuvaryn.agents.contract import AgentContract
from nuvaryn.ingestion.dispatcher import Dispatcher, DispatchPolicy
from nuvaryn.ingestion.domain.events import GuardEvent, IncomingEvent
from nuvaryn.orchestration.domain.work_item import WorkItemRules
from nuvaryn.orchestration.housekeeping import catch_up
from nuvaryn.orchestration.ports import Claimed, RunResult
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.databases import Database, database_url, engine_for
from nuvaryn.types import FencedRef

pytestmark = pytest.mark.anyio

T0 = 1_800_000_000_000_000
S = 1_000_000
RULES = WorkItemRules(cooldown_us=300 * S, daily_cap=2)
NO_COALESCING = replace(RULES, coalescing=False)


def _contract() -> AgentContract:
    return AgentContract.model_validate(
        {
            "schema_version": 1,
            "name": "triage",
            "version": "1",
            "agent": "x:agent",
            "plan_schema": "x:P",
            "deps_factory": "x:make_deps",
            "model_role": "default",
            "triggers": [{"kind": "manual"}],
            "work_key": "triage:{source_instance}",
            "limits": {
                "max_requests": 1,
                "max_tool_calls": 1,
                "max_input_tokens": 1,
                "max_output_tokens": 1,
                "max_output_tokens_per_request": 1,
                "max_wall_time_s": 1,
                "worst_case_usd": "0.01",
            },
            "actions": [{"type": "note", "params_schema": "x:N", "executor": "x:E"}],
            "approval": "required",
            "reads": [],
        }
    )


@pytest.fixture
def clock() -> ControllableClock:
    return ControllableClock(T0)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
async def ledger(
    request: pytest.FixtureRequest, tmp_path: Path, clock: ControllableClock
) -> AsyncIterator[SqlLedger]:
    """The contract suite's ledger with this module's work-item rules."""
    database: Database = request.param
    async with database_url(request.config, database, tmp_path) as url:
        engine = engine_for(url)
        await upgrade_head(engine)
        yield SqlLedger(engine, clock, work_item_rules=RULES)
        await engine.dispose()


class Harness:
    def __init__(self, ledger: SqlLedger, clock: ControllableClock) -> None:
        self.ledger = ledger
        self.clock = clock
        self._n = 0

    async def event(
        self, *, actor: str | None = None, source: Any = "manual", key: str = "42"
    ) -> int:
        self._n += 1
        result = await SqlEventInbox(self.ledger, self.clock).store(
            IncomingEvent(
                source=source,
                source_instance="manual" if source == "manual" else "github.com",
                delivery_id=f"d-{self._n}",
                event_type="manual",
                actor=actor,
                event_time=self.clock.now(),
                payload={"key": key},
                target_agent="triage",
                trace_id=f"t-{self._n}",
            )
        )
        return result.id

    async def dispatch(
        self,
        guard: Callable[[GuardEvent], bool] | None = None,
        policy: DispatchPolicy | None = None,
    ) -> None:
        dispatcher = Dispatcher(
            self.ledger,
            {"triage": _contract()},
            self.clock,
            "dispatcher:test",
            policy=policy or DispatchPolicy(rules=RULES),
            guards={"triage": guard} if guard else None,
        )
        await dispatcher.dispatch_pending()

    async def rows(self, table: Any) -> list[dict[str, Any]]:
        async with self.ledger.engine.connect() as conn:
            stmt = select(table).order_by(*table.primary_key.columns)
            return [dict(r) for r in (await conn.execute(stmt)).mappings()]

    async def claim(self) -> Claimed:
        now = self.clock.now()
        async with self.ledger.transaction() as session:
            claimed = await session.claim_next_run("w", now, now + 60 * S, "2027-01-15", 10**12)
        assert isinstance(claimed, Claimed)
        return claimed

    async def finish(self, claimed: Claimed) -> int | None:
        ref = FencedRef(claimed.run.id, claimed.fencing_token)
        async with self.ledger.transaction() as session:
            effects = await session.write_run_result(
                ref, RunResult(state="completed_noop", attempt_no=claimed.attempt_no)
            )
        return effects.follow_up_run_id


@pytest.fixture
def h(ledger: SqlLedger, clock: ControllableClock) -> Harness:
    return Harness(ledger, clock)


async def test_self_authored_event_writes_only_the_event_state(h: Harness) -> None:
    await h.event(actor="nuvaryn-bot", source="github")
    policy = DispatchPolicy(rules=RULES, bot_identities={"github:github.com": ["nuvaryn-bot"]})

    await h.dispatch(policy=policy)

    [event] = await h.rows(s.trigger_events)
    assert event["state"] == "dropped_self_authored"
    assert "nuvaryn-bot" in event["outcome_reason"]
    assert await h.rows(s.trigger_event_agents) == []
    assert await h.rows(s.work_items) == []


async def test_disabled_self_drop_keeps_the_bot_event(h: Harness) -> None:
    await h.event(actor="nuvaryn-bot")
    bots = {"manual:manual": ["nuvaryn-bot"]}

    await h.dispatch(policy=DispatchPolicy(rules=RULES, bot_identities=bots, self_event_drop=False))

    [event] = await h.rows(s.trigger_events)
    assert event["state"] == "dispatched"


def _no(event: GuardEvent) -> bool:
    return False


def _broken(event: GuardEvent) -> bool:
    raise RuntimeError("boom")


@pytest.mark.parametrize(
    ("guard", "reason"), [(_no, "guard returned false"), (_broken, "guard_error")]
)
async def test_guard_skip_writes_only_the_agent_row(
    h: Harness, guard: Callable[[GuardEvent], bool], reason: str
) -> None:
    await h.event()

    await h.dispatch(guard=guard)

    [event] = await h.rows(s.trigger_events)
    assert event["state"] == "skipped_guard"
    [agent] = await h.rows(s.trigger_event_agents)
    assert (agent["outcome"], agent["reason"]) == ("skipped_guard", reason)
    assert agent["work_item_id"] is None
    assert await h.rows(s.work_items) == []
    assert await h.rows(s.runs) == []


async def test_guard_sees_the_event_fields(h: Harness) -> None:
    seen: list[GuardEvent] = []
    await h.event(actor="ben")

    await h.dispatch(guard=lambda e: seen.append(e) is None)

    [event] = seen
    assert (event.actor, event.payload["key"], event.source) == ("ben", "42", "manual")
    [row] = await h.rows(s.trigger_events)
    assert row["state"] == "dispatched"


async def test_first_run_counts_and_starts_now(h: Harness) -> None:
    await h.event()

    await h.dispatch()

    [item] = await h.rows(s.work_items)
    assert (item["runs_today"], item["runs_day"]) == (1, "2027-01-15")
    [run] = await h.rows(s.runs)
    assert run["not_before"] == T0


async def test_cap_reached_marks_the_event_capped(h: Harness) -> None:
    for _ in range(2):
        await h.event()
        await h.dispatch()
        await h.finish(await h.claim())
        await h.clock.advance(400)
    await h.event()

    await h.dispatch()

    events = await h.rows(s.trigger_events)
    assert events[-1]["state"] == "capped"
    assert len(await h.rows(s.runs)) == 2


async def test_new_run_waits_for_the_cooldown_from_the_previous_start(h: Harness) -> None:
    await h.event()
    await h.dispatch()
    claimed = await h.claim()
    await h.finish(claimed)
    await h.clock.advance(10)
    await h.event()

    await h.dispatch()

    runs = await h.rows(s.runs)
    assert runs[-1]["not_before"] == T0 + 300 * S


async def test_disabled_coalescing_waits_for_the_follow_up(h: Harness) -> None:
    await h.event()
    await h.dispatch()
    await h.event()

    await h.dispatch(policy=DispatchPolicy(rules=NO_COALESCING))

    agents = await h.rows(s.trigger_event_agents)
    assert (agents[-1]["outcome"], agents[-1]["run_id"]) == ("coalesced", None)


async def test_event_during_a_run_creates_one_follow_up_at_run_end(h: Harness) -> None:
    await h.event()
    await h.dispatch()
    claimed = await h.claim()
    await h.event()
    await h.dispatch()
    await h.clock.advance(5)

    follow_up = await h.finish(claimed)

    assert follow_up is not None
    runs = await h.rows(s.runs)
    assert [r["state"] for r in runs] == ["completed_noop", "queued"]
    assert runs[1]["id"] == follow_up
    assert runs[1]["not_before"] == T0 + 300 * S
    assert runs[1]["trace_id"] == runs[0]["trace_id"]
    [item] = await h.rows(s.work_items)
    assert item["runs_today"] == 2


async def test_run_end_without_new_input_creates_no_follow_up(h: Harness) -> None:
    await h.event()
    await h.dispatch()

    assert await h.finish(await h.claim()) is None
    assert len(await h.rows(s.runs)) == 1


async def test_capped_follow_up_is_left_for_the_catch_up(h: Harness) -> None:
    await h.event()
    await h.dispatch()
    await h.finish(await h.claim())
    await h.clock.advance(400)
    await h.event()
    await h.dispatch()
    claimed = await h.claim()
    await h.event()
    await h.dispatch()

    assert await h.finish(claimed) is None
    [item] = await h.rows(s.work_items)
    assert item["pending_version"] > item["processed_version"]


async def test_catch_up_queues_one_run_for_a_capped_item_on_the_next_day(h: Harness) -> None:
    await h.event()
    await h.dispatch()
    await h.finish(await h.claim())
    await h.clock.advance(400)
    await h.event()
    await h.dispatch()
    await h.finish(await h.claim())
    await h.event()
    await h.dispatch()
    assert await catch_up(h.ledger) == []
    await h.clock.advance(86_400)

    [run_id] = await catch_up(h.ledger)

    assert await catch_up(h.ledger) == []
    runs = await h.rows(s.runs)
    assert (runs[-1]["id"], runs[-1]["state"]) == (run_id, "queued")
    [item] = await h.rows(s.work_items)
    assert (item["runs_day"], item["runs_today"]) == ("2027-01-16", 1)


async def test_the_catch_up_run_receives_the_capped_events(h: Harness) -> None:
    """A capped event is never silently lost: the catch-up run gets it as input."""
    await h.event()
    await h.dispatch()
    await h.finish(await h.claim())
    await h.clock.advance(400)
    await h.event()
    await h.dispatch()
    await h.finish(await h.claim())
    capped = [await h.event(), await h.event()]
    await h.dispatch()
    assert {r["outcome"] for r in await h.rows(s.trigger_event_agents)} >= {"capped"}
    await h.clock.advance(86_400)
    await catch_up(h.ledger)

    claimed = await h.claim()

    assert [e.id for e in claimed.inputs] == capped


async def test_without_coalescing_a_run_takes_only_the_events_before_its_creation(
    h: Harness,
) -> None:
    h.ledger = SqlLedger(h.ledger.engine, h.clock, work_item_rules=NO_COALESCING)
    policy = DispatchPolicy(rules=NO_COALESCING)
    await h.event()
    await h.dispatch(policy=policy)
    await h.event()  # while the first run is still queued
    await h.dispatch(policy=policy)

    first = await h.claim()
    assert [len(first.inputs), first.run.input_version] == [1, 1]
    follow_up = await h.finish(first)
    assert follow_up is not None
    await h.event()  # while the follow-up is still queued
    await h.dispatch(policy=policy)
    await h.clock.advance(300)

    second = await h.claim()
    assert second.run.id == follow_up
    assert [len(second.inputs), second.run.input_version] == [1, 2]


@pytest.mark.parametrize("key", [secrets.token_hex(6000), "a\x00b"])
async def test_a_hostile_key_does_not_block_the_next_event(h: Harness, key: str) -> None:
    await h.event(key=key)
    await h.event(key="fine")

    await h.dispatch()

    states = [e["state"] for e in await h.rows(s.trigger_events)]
    assert "received" not in states
    assert states[1] == "dispatched"


async def test_an_event_whose_dispatch_fails_is_left_and_retried_on_the_next_pass(
    h: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    broken = await h.event(key="broken")
    await h.event(key="fine")
    upsert = SqlLedgerSession.upsert_work_item

    async def fails(self: SqlLedgerSession, agent: str, work_key: str) -> Any:
        if work_key.endswith("broken"):
            raise RuntimeError("cannot be dispatched")
        return await upsert(self, agent, work_key)

    with monkeypatch.context() as patched:
        patched.setattr(SqlLedgerSession, "upsert_work_item", fails)
        await h.dispatch()
    states = [e["state"] for e in await h.rows(s.trigger_events)]
    assert states == ["received", "dispatched"]
    assert f"event {broken}" in caplog.text

    await h.dispatch()
    assert [e["state"] for e in await h.rows(s.trigger_events)] == ["dispatched"] * 2
