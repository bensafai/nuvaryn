"""Plugin fixtures (hooks-and-test-plugin.md "Test plugin")."""

from __future__ import annotations

import pytest

from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.settings import Settings
from nuvaryn.testing.clock import ControllableClock


def test_settings_override_is_nested_and_validated(nuvaryn_settings: Settings) -> None:
    changed = nuvaryn_settings.override(worker__run_slots=7)
    assert changed.worker.run_slots == 7
    assert changed.models.offline is True  # test profile forces offline


async def test_ledger_is_migrated_and_empty(ledger: SqlLedger, clock: ControllableClock) -> None:
    assert await ledger.pending_migrations() == []
    async with ledger.reader() as reader:
        assert list(await reader.list_runs()) == []
    assert clock.now() == 0


AGENT = """
from typing import Literal
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
from nuvaryn import AgentContract, Plan

class Note(BaseModel):
    text: str

class NoteAction(BaseModel):
    type: Literal["note"]
    params: Note

class NotePlan(Plan):
    actions: list[NoteAction]

agent = Agent(TestModel(), output_type=NotePlan)

class NoteExecutor:
    async def check_preconditions(self, params, ctx): ...
    async def send(self, params, ctx): ...

def make_deps(read_clients, settings):
    return None

contract = AgentContract.model_validate({
    "schema_version": 1, "name": "hello", "version": "1",
    "agent": f"{__name__}:agent", "plan_schema": f"{__name__}:NotePlan",
    "deps_factory": f"{__name__}:make_deps", "model_role": "default",
    "triggers": [{"kind": "manual"}], "work_key": "hello:{source_instance}/{payload.key}",
    "limits": {
        "max_requests": 5, "max_tool_calls": 10, "max_input_tokens": 20000,
        "max_output_tokens": 4000, "max_output_tokens_per_request": 1000,
        "max_wall_time_s": 120, "worst_case_usd": "0.50",
    },
    "actions": [{"type": "note", "params_schema": f"{__name__}:Note",
                 "executor": f"{__name__}:NoteExecutor",
                 "effect_class": "idempotent"}],
    "approval": "required", "reads": [],
})
"""

TOML = """
[budget]
daily_cap_usd = "5"
[models]
offline = true
[models.roles.default]
chain = [{provider = "openai", model = "m"}]
[models.embedding_roles.search]
chain = [{provider = "openai", model = "emb"}]
[agents]
enabled = ["hello"]
[agents.hello]
contract = "hello_agent:contract"
"""

CONFTEST = """
import pytest

@pytest.fixture
def anyio_backend():
    return "asyncio"
"""

TESTS = """
import pytest
from sqlalchemy import select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.mock.executor import MockExecutor, SimulatedCrash
from nuvaryn.routing.metering import MeteredModel, RunMeter
from nuvaryn.types import FencedRef

PLAN = {"conclusion": "c", "actions": [{"type": "note", "params": {"text": "x"}}]}


class _Sink:
    async def open(self, rec):
        return 1

    async def close(self, call_id, actual):
        pass


def test_plugin_loads_through_the_entry_point(request):
    assert request.config.pluginmanager.get_plugin("nuvaryn") is not None


async def test_fixtures_exist(runtime, fake_model, fake_embedder, mock_executor):
    assert isinstance(fake_model(), MeteredModel)
    meter = RunMeter(_Sink(), FencedRef(1, 1), 1, 1, None)
    first = await fake_embedder(meter).embed(["a", "b"], role="search")
    again = await fake_embedder(meter).embed(["a", "b"], role="search")
    assert [list(v) for v in first] == [list(v) for v in again]
    assert isinstance(mock_executor("note"), MockExecutor)
    assert set(runtime.executors["hello"]) == {"note"}


async def _proposed(runtime, fake_model, key="a"):
    runtime.models["default"] = fake_model(custom_output_args=PLAN)
    await runtime.dispatch("hello", {"key": key})
    await runtime.drain()
    async with runtime.ledger.reader() as reader:
        return list(await reader.list_approvals(state="pending"))


async def test_clock_drives_approval_expiry(runtime, fake_model, clock):
    [approval] = await _proposed(runtime, fake_model)
    await clock.advance(72 * 3600 - 1)
    await runtime.drain()
    async with runtime.ledger.reader() as reader:
        assert (await reader.get_approval(approval.id)).state == "pending"
    await clock.advance(1)
    await runtime.drain()
    async with runtime.ledger.reader() as reader:
        row = await reader.get_approval(approval.id)
    assert (row.state, row.expired_reason) == ("expired", "timeout")


async def test_clock_drives_budget_days(runtime, fake_model, clock):
    await _proposed(runtime, fake_model, "a")
    await clock.advance(24 * 3600)
    await _proposed(runtime, fake_model, "b")
    async with runtime.ledger.engine.connect() as conn:
        rows = await conn.execute(select(s.budget_days.c.day).order_by(s.budget_days.c.day))
    days = list(rows.scalars())
    assert days == ["1970-01-01", "1970-01-02"]


async def test_clock_drives_execution_leases(runtime, fake_model, clock, mock_executor):
    note = mock_executor("note")
    runtime.executors["hello"]["note"] = note
    [approval] = await _proposed(runtime, fake_model)
    await runtime.decide(approval.id, "approve")
    note.faults.add("before_send")
    with pytest.raises(SimulatedCrash):
        await runtime.drain()
    note.faults.clear()

    await runtime.drain()
    assert note.sends == []  # the crashed attempt still holds its lease
    await clock.advance(runtime.settings.worker.lease_s + 1)
    await runtime.drain()  # the receipt-less attempt becomes ambiguous, retried after backoff
    assert note.sends == []
    await clock.advance(runtime.settings.executor.backoff_base_s)
    await runtime.drain()
    assert len(note.sends) == 1
"""


def test_runtime_fixtures_drive_a_project_offline_by_the_clock(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(hello_agent=AGENT, conftest=CONFTEST, test_project=TESTS)
    (pytester.path / "nuvaryn.toml").write_text(TOML, encoding="utf-8")
    pytester.makeini("[pytest]\nanyio_mode = auto\n")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=5)


RULES_TESTS = """
PLAN = {"conclusion": "c", "actions": [{"type": "note", "params": {"text": "x"}}]}


async def test_a_capped_work_item_gets_no_catch_up_run_the_same_day(runtime, fake_model, clock):
    runtime.models["default"] = fake_model(custom_output_args=PLAN)
    await runtime.dispatch("hello", {"key": "a"})
    await runtime.drain()
    await clock.advance(600)  # past every cooldown
    await runtime.dispatch("hello", {"key": "a"})  # capped by the project's daily_run_cap = 1
    await runtime.drain()  # the catch-up sweep must apply the same cap
    async with runtime.ledger.reader() as reader:
        assert len(await reader.list_runs()) == 1
"""


def test_the_ledger_fixture_applies_the_project_dispatch_rules(pytester: pytest.Pytester) -> None:
    """Catch-up runs follow the project's overridden dispatch rules."""
    pytester.makepyfile(hello_agent=AGENT, conftest=CONFTEST, test_rules=RULES_TESTS)
    toml = TOML + "[dispatch]\ndaily_run_cap = 1\ncooldown_s = 60\n"
    (pytester.path / "nuvaryn.toml").write_text(toml, encoding="utf-8")
    pytester.makeini("[pytest]\nanyio_mode = auto\n")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1)
