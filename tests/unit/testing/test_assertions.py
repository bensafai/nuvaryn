"""Assertion helpers and webhook fixtures of the plugin."""

from __future__ import annotations

import pytest
from test_plugin_fixtures import AGENT, TOML

CONFTEST = """
import pytest

@pytest.fixture
def anyio_backend():
    return "asyncio"

@pytest.fixture
def nuvaryn_settings(nuvaryn_settings):
    sources = {"github": {"github.com": {"secrets": ["s3cret"]}}}
    return nuvaryn_settings.override(ingestion__sources=sources)
"""

TESTS = r"""
import pytest
from sqlalchemy import select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.testing.assertions import (
    assert_event_coalesced,
    assert_no_side_effects,
    assert_plan_proposed,
    assert_run_budget_blocked,
)

PLAN = {"conclusion": "c", "actions": [{"type": "note", "params": {"text": "x"}}]}
ISSUE = {
    "action": "opened",
    "sender": {"login": "octocat"},
    "repository": {"name": "r", "owner": {"login": "o"}},
    "issue": {"number": 1},
}


async def _run_ids(runtime):
    async with runtime.ledger.reader() as reader:
        return [r.id for r in await reader.list_runs()]


async def _proposed(runtime, fake_model):
    runtime.models["default"] = fake_model(custom_output_args=PLAN)
    await runtime.dispatch("hello", {"key": "a"})
    await runtime.drain()
    [run_id] = await _run_ids(runtime)
    return run_id


async def test_plan_proposed_matches_plan_fields(runtime, fake_model):
    run_id = await _proposed(runtime, fake_model)
    content = await assert_plan_proposed(runtime.ledger, run_id, conclusion="c")
    assert content["actions"][0]["type"] == "note"
    with pytest.raises(AssertionError, match=r"conclusion.*run \d+ is proposed"):
        await assert_plan_proposed(runtime.ledger, run_id, conclusion="other")
    with pytest.raises(AssertionError, match="no plan.*does not exist"):
        await assert_plan_proposed(runtime.ledger, run_id + 1)


async def test_no_side_effects_until_an_executor_sends(runtime, fake_model, mock_executor):
    note = mock_executor("note")
    runtime.executors["hello"]["note"] = note
    await _proposed(runtime, fake_model)
    await assert_no_side_effects(runtime.ledger, note)

    async with runtime.ledger.reader() as reader:
        [approval] = await reader.list_approvals(state="pending")
    await runtime.decide(approval.id, "approve")
    await runtime.drain()
    with pytest.raises(AssertionError, match=r"execution attempt.*runs: \d+ proposed"):
        await assert_no_side_effects(runtime.ledger)
    async with runtime.ledger.engine.begin() as conn:
        await conn.execute(s.execution_receipts.delete())
        await conn.execute(s.execution_attempts.delete())
    with pytest.raises(AssertionError, match="send"):
        await assert_no_side_effects(runtime.ledger, note)


async def test_run_budget_blocked(runtime, fake_model):
    async with runtime.ledger.engine.begin() as conn:
        await conn.execute(
            s.budget_days.insert().values(
                day="1970-01-01", spent_nanos=10**12, reserved_nanos=0
            )
        )
    await runtime.dispatch("hello", {"key": "a"})
    await runtime.step()
    [run_id] = await _run_ids(runtime)
    await assert_run_budget_blocked(runtime.ledger, run_id)

    async with runtime.ledger.engine.begin() as conn:
        await conn.execute(s.budget_days.update().values(spent_nanos=0))
    runtime.models["default"] = fake_model(custom_output_args=PLAN)
    await runtime.drain()
    with pytest.raises(AssertionError, match="budget_blocked"):
        await assert_run_budget_blocked(runtime.ledger, run_id)


async def test_event_coalesced(runtime, fake_model):
    runtime.models["default"] = fake_model(custom_output_args=PLAN)
    first = await runtime.dispatch("hello", {"key": "a"})
    second = await runtime.dispatch("hello", {"key": "a"})
    await runtime.step()
    await assert_event_coalesced(runtime.ledger, second)
    with pytest.raises(AssertionError, match=r"dispatched.*runs: \d+ proposed"):
        await assert_event_coalesced(runtime.ledger, first)


async def test_signed_webhook_is_accepted_through_the_api_client(
    api_client, signed_webhook, ledger
):
    response = await api_client.post(**signed_webhook("github", "issues.opened", ISSUE))
    assert response.status_code == 202, response.text
    again = await api_client.post(
        **signed_webhook("github", "issues.opened", ISSUE, delivery="other")
    )
    assert again.json()["duplicate"] is False
    async with ledger.engine.connect() as conn:
        rows = (await conn.execute(select(s.trigger_events))).all()
    assert [(r.event_type, r.actor) for r in rows] == [("issues.opened", "octocat")] * 2


async def test_signed_webhook_signature_covers_the_body(api_client, signed_webhook):
    request = signed_webhook("github", "issues.opened", ISSUE)
    request["content"] = request["content"] + b" "
    assert (await api_client.post(**request)).status_code == 401
"""


def test_assertions_and_webhook_fixtures(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(hello_agent=AGENT, conftest=CONFTEST, test_project=TESTS)
    (pytester.path / "nuvaryn.toml").write_text(TOML, encoding="utf-8")
    pytester.makeini("[pytest]\nanyio_mode = auto\n")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=6)
