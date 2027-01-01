"""Executor attempt protocol, preconditions, reconciliation and the pre-send lease check."""

from __future__ import annotations

import contextlib
import itertools
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from pydantic_ai.models import override_allow_model_requests
from sqlalchemy import select

from nuvaryn import hooks
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import MockExecutor, SimulatedCrash
from nuvaryn.governance.domain.approval import ApprovalConflict
from nuvaryn.governance.domain.execution_policy import EffectClass
from nuvaryn.governance.domain.plan_hash import plan_hash
from nuvaryn.governance.executor_loop import ExecutorLoop
from nuvaryn.governance.ports import (
    Ambiguous,
    Applied,
    DeciderIdentity,
    ExecutionContext,
    PermanentFailure,
    PreconditionResult,
    RetryableFailure,
    SendResult,
    Success,
)
from nuvaryn.governance.service import LedgerApprovalService
from nuvaryn.orchestration.ports import Claimed, NewPlan, RunResult
from nuvaryn.runtime.roles import ledger_engine
from nuvaryn.settings import Settings, load_settings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.types import FencedRef

from .conftest import run_cli
from .test_run_limits import (
    T0,
    _contract,  # pyright: ignore[reportPrivateUsage]
    _FailsOnce,  # pyright: ignore[reportPrivateUsage]
    _Flaky,  # pyright: ignore[reportPrivateUsage]
    _queue,  # pyright: ignore[reportPrivateUsage]
)

LEASE_S = 120  # worker.lease_s default
TIMEOUT_S = 30  # executor.call_timeout_s default
BACKOFF_S = 2  # executor.backoff_base_s default


class Recording(MockExecutor):
    """Logs the order of precondition checks and sends across executors."""

    def __init__(self, log: list[str], action_type: str, **kwargs: Any) -> None:
        super().__init__(action_type, **kwargs)
        self.log = log

    async def check_preconditions(self, params: Any, ctx: ExecutionContext) -> Any:
        self.log.append(f"pre:{self.action_type}")
        return await super().check_preconditions(params, ctx)

    async def send(self, params: Any, ctx: ExecutionContext) -> SendResult:
        self.log.append(f"send:{self.action_type}")
        return await super().send(params, ctx)


@pytest.fixture
async def ledger(project: Path) -> AsyncIterator[SqlLedger]:
    engine = ledger_engine(_settings(project), project)
    yield SqlLedger(engine, ControllableClock(T0))
    await engine.dispose()


def _settings(project: Path) -> Settings:
    return load_settings(project, profile="dev").settings


async def _approve(
    ledger: SqlLedger,
    clock: ControllableClock,
    executors: list[MockExecutor],
    max_attempts: int = 5,
    key: str = "manual",
    deciders: int = 1,
) -> list[int]:
    """A proposed plan with one action per executor, approved. Its execution ids in plan order."""
    contract = _contract()
    await _queue(ledger, contract, key)
    async with ledger.transaction() as session:
        claimed = await session.claim_next_run("w-1", T0, T0 + 10**9, "2027-01-15", 10**12)
    assert isinstance(claimed, Claimed)
    actions = [{"type": e.action_type, "params": {"text": e.action_type}} for e in executors]
    plan = NewPlan(
        "1", plan_hash("1", actions), len(actions), "c", {"conclusion": "c", "actions": actions}
    )
    result = RunResult("proposed", claimed.attempt_no, plan=plan, approval_expires_at=T0 + 10**12)
    async with ledger.transaction() as session:
        effects = await session.write_run_result(
            FencedRef(claimed.run.id, claimed.fencing_token), result
        )
    assert effects.approval_id is not None
    classes: dict[str, dict[str, EffectClass]] = {
        contract.name: {e.action_type: e.effect_class for e in executors}
    }
    service = LedgerApprovalService(ledger, clock, classes, max_attempts=max_attempts)
    approval_id = effects.approval_id

    async def decide() -> None:
        with contextlib.suppress(ApprovalConflict):  # a racing decider lost
            await service.decide(
                approval_id, "approve", plan.plan_hash, DeciderIdentity("cli", "t"), None
            )

    async with anyio.create_task_group() as tg:
        for _ in range(deciders):
            tg.start_soon(decide)
    return [x["id"] for x in await _rows(ledger, s.executions)]


def _loop(
    ledger: SqlLedger,
    clock: ControllableClock,
    project: Path,
    executors: list[MockExecutor],
    monotonic: Callable[[], float] = lambda: 0.0,
) -> ExecutorLoop:
    return ExecutorLoop(
        ledger,
        clock,
        {"limited": {e.action_type: e for e in executors}},
        worker_id="x-1",
        settings=_settings(project),
        monotonic=monotonic,
    )


async def _rows(ledger: SqlLedger, table: Any) -> list[dict[str, Any]]:
    async with ledger.engine.connect() as conn:
        return [
            dict(r) for r in (await conn.execute(select(table).order_by(table.c.id))).mappings()
        ]


async def test_attempt_is_recorded_before_send_and_the_receipt_after(
    ledger: SqlLedger, project: Path
) -> None:
    clock = ControllableClock(T0)
    note = MockExecutor("note")
    [execution_id] = await _approve(ledger, clock, [note])
    note.faults.add("before_send")

    with pytest.raises(SimulatedCrash):
        await _loop(ledger, clock, project, [note]).run_once()

    [attempt] = await _rows(ledger, s.execution_attempts)
    assert (attempt["execution_id"], attempt["attempt_no"], attempt["kind"]) == (
        execution_id,
        1,
        "send",
    )
    assert attempt["fencing_token"] == 1
    assert await _rows(ledger, s.execution_receipts) == []
    assert note.sends == []

    clock_after_lease = ControllableClock(T0 + (LEASE_S + 1) * 1_000_000)
    assert await _loop(ledger, clock_after_lease, project, [note]).run_once() == execution_id
    assert await _loop(ledger, clock_after_lease, project, [note]).run_once() is None  # backoff
    later = ControllableClock(T0 + (LEASE_S + 60) * 1_000_000)
    assert await _loop(ledger, later, project, [note]).run_once() == execution_id

    receipts = await _rows(ledger, s.execution_receipts)
    assert [r["status"] for r in receipts] == ["ambiguous", "success"]  # orphan, then the resend
    [execution] = await _rows(ledger, s.executions)
    key = execution["idempotency_key"]
    assert (execution["state"], execution["external_ref"]) == ("succeeded", f"mock:{key}")
    assert receipts[1]["external_ref"] == f"mock:{key}"
    assert note.duplicates == []


async def test_preconditions_run_right_before_each_action_and_a_failure_skips_the_rest(
    ledger: SqlLedger, project: Path
) -> None:
    clock = ControllableClock(T0)
    log: list[str] = []
    executors: list[MockExecutor] = [
        Recording(log, "note"),
        Recording(log, "mail", precondition_ok=False),
        Recording(log, "page"),
    ]
    ids = await _approve(ledger, clock, executors)
    loop = _loop(ledger, clock, project, executors)

    assert await loop.run_once() == ids[0]
    assert await loop.run_once() == ids[1]
    assert await loop.run_once() is None

    assert log == ["pre:note", "send:note", "pre:mail"]
    rows = await _rows(ledger, s.executions)
    assert [(r["state"], r["outcome_reason"]) for r in rows] == [
        ("succeeded", None),
        ("skipped_precondition", "mock precondition failed"),
        ("skipped_precondition", "earlier precondition failed"),
    ]
    attempts = await _rows(ledger, s.execution_attempts)
    assert [a["execution_id"] for a in attempts] == [ids[0]]


async def test_an_approved_plan_executes_in_order_without_any_model_call(
    ledger: SqlLedger, project: Path
) -> None:
    clock = ControllableClock(T0)
    log: list[str] = []
    executors: list[MockExecutor] = [Recording(log, "note"), Recording(log, "page")]
    ids = await _approve(ledger, clock, executors)
    loop = _loop(ledger, clock, project, executors)

    with override_allow_model_requests(False):  # any model request would raise
        assert [await loop.run_once() for _ in ids] == ids

    assert log == ["pre:note", "send:note", "pre:page", "send:page"]  # plan order
    assert await _rows(ledger, s.call_records) == []  # no metered request during execution
    rows = await _rows(ledger, s.executions)
    assert all(r["idempotency_key"] and r["effect_class"] for r in rows)


@pytest.mark.parametrize(
    ("flag", "state_after", "sends"),
    [("--applied", "succeeded", 1), ("--not-applied", "succeeded", 2)],
)
async def test_reconciliation_required_blocks_later_actions_until_the_operator_resolves(
    ledger: SqlLedger, project: Path, flag: str, state_after: str, sends: int
) -> None:
    clock = ControllableClock(T0)
    mail = MockExecutor("mail", effect_class="unsafe")
    note = MockExecutor("note")
    ids = await _approve(ledger, clock, [mail, note])
    mail.send_results.append(Ambiguous("connection reset"))
    loop = _loop(ledger, clock, project, [mail, note])

    assert await loop.run_once() == ids[0]
    assert await loop.run_once() is None  # the later action is blocked
    first = (await _rows(ledger, s.executions))[0]
    assert (first["state"], first["outcome_reason"]) == (
        "reconciliation_required",
        "connection reset",
    )
    assert run_cli(project, "executions", "resolve", str(ids[1]), "--applied")[0] == 6

    code, out, err = run_cli(
        project, "executions", "resolve", str(ids[0]), flag, "--reason", "checked"
    )
    assert code == 0, err
    assert str(ids[0]) in out

    while await loop.run_once() is not None:
        pass
    rows = await _rows(ledger, s.executions)
    assert [r["state"] for r in rows] == [state_after, "succeeded"]
    assert rows[0]["resolved_by"].startswith("cli:")
    assert rows[0]["resolution"] == flag.removeprefix("--").replace("-", "_")
    assert len(mail.sends) == sends
    assert run_cli(project, "executions", "resolve", "999", "--applied")[0] == 7


async def test_not_applied_resolution_sends_a_reconcilable_action_at_its_attempt_limit(
    ledger: SqlLedger, project: Path
) -> None:
    """The operator determined the effect is absent, so the action sends again even
    though its attempts are exhausted, instead of reconciling once more."""
    clock = ControllableClock(T0)
    sync = MockExecutor("sync", effect_class="reconcilable")
    [execution_id] = await _approve(ledger, clock, [sync], max_attempts=1)
    sync.send_results.append(Ambiguous("connection reset"))
    loop = _loop(ledger, clock, project, [sync])

    assert await loop.run_once() == execution_id
    await clock.advance(BACKOFF_S)
    assert await loop.run_once() == execution_id  # the one reconcile past the limit
    assert (await _rows(ledger, s.executions))[0]["state"] == "reconciliation_required"
    args = ["executions", "resolve", str(execution_id), "--not-applied", "--reason", "checked"]
    assert run_cli(project, *args)[0] == 0

    assert await loop.run_once() == execution_id
    [row] = await _rows(ledger, s.executions)
    assert row["state"] == "succeeded"
    assert len(sync.sends) == 2
    attempts = await _rows(ledger, s.execution_attempts)
    assert [a["kind"] for a in attempts] == ["send", "reconcile", "send"]


@pytest.mark.parametrize("crash", [False, True])
async def test_an_ambiguous_last_send_is_reconciled_exactly_once(
    ledger: SqlLedger, project: Path, crash: bool
) -> None:
    clock = ControllableClock(T0)
    sync = MockExecutor("sync", effect_class="reconcilable")
    [execution_id] = await _approve(ledger, clock, [sync], max_attempts=1)
    sync.faults.add("after_send")  # the effect happened, its response is lost
    loop = _loop(ledger, clock, project, [sync])
    with pytest.raises(SimulatedCrash):
        await loop.run_once()
    await clock.advance(LEASE_S + 1)
    assert await loop.run_once() == execution_id  # settles the attempt without a receipt
    await clock.advance(BACKOFF_S)

    if crash:
        sync.faults.add("during_reconcile")
        with pytest.raises(SimulatedCrash):
            await loop.run_once()
        await clock.advance(LEASE_S + 1)
    assert await loop.run_once() == execution_id

    [row] = await _rows(ledger, s.executions)
    # a crashed reconcile leaves the outcome open, it is not a second ambiguous send
    assert row["state"] == ("reconciliation_required" if crash else "succeeded")
    assert await loop.run_once() is None
    assert (len(sync.sends), len(sync.reconciles)) == (1, 1)


async def test_an_ambiguous_send_the_operator_allowed_is_never_repeated(
    ledger: SqlLedger, project: Path
) -> None:
    clock = ControllableClock(T0)
    sync = MockExecutor("sync", effect_class="reconcilable")
    [execution_id] = await _approve(ledger, clock, [sync], max_attempts=1)
    sync.send_results += [Ambiguous("connection reset"), Ambiguous("connection reset")]
    loop = _loop(ledger, clock, project, [sync])
    await loop.run_once()
    await clock.advance(BACKOFF_S)
    await loop.run_once()
    args = ["executions", "resolve", str(execution_id), "--not-applied", "--reason", "checked"]
    assert run_cli(project, *args)[0] == 0

    assert await loop.run_once() == execution_id
    await clock.advance(600)

    assert await loop.run_once() is None  # `not_applied` covered the earlier send only
    [row] = await _rows(ledger, s.executions)
    assert row["state"] == "reconciliation_required"
    assert len(sync.sends) == 2


@pytest.mark.parametrize("effect", ["idempotent", "reconcilable", "unsafe"])
async def test_executor_aborts_without_sending_when_the_lease_is_too_short(
    ledger: SqlLedger, project: Path, effect: EffectClass
) -> None:
    clock = ControllableClock(T0)
    note = MockExecutor("note", effect_class=effect)
    [execution_id] = await _approve(ledger, clock, [note])
    readings = iter([0.0, LEASE_S - TIMEOUT_S + 0.5])  # at claim, after the attempt commit

    assert (
        await _loop(ledger, clock, project, [note], lambda: next(readings)).run_once()
        == execution_id
    )

    assert note.sends == []
    [attempt] = await _rows(ledger, s.execution_attempts)
    assert attempt["execution_id"] == execution_id
    # A definitive "not sent" receipt: an unsafe action never reaches reconciliation_required.
    [receipt] = await _rows(ledger, s.execution_receipts)
    assert receipt["status"] == "retryable_failure"
    assert "not sent" in receipt["error"]
    [execution] = await _rows(ledger, s.executions)
    assert execution["state"] == "pending"


HEARTBEAT_S = 20  # worker.heartbeat_s default


class Blocking(MockExecutor):
    """A send that stays in flight until the test lets it finish."""

    def __init__(self) -> None:
        super().__init__("note")
        self.started, self.finish = anyio.Event(), anyio.Event()

    async def send(self, params: Any, ctx: ExecutionContext) -> SendResult:
        self.started.set()
        await self.finish.wait()
        return await super().send(params, ctx)


async def test_a_long_send_renews_the_execution_lease(ledger: SqlLedger, project: Path) -> None:
    clock = ControllableClock(T0)
    note = Blocking()
    await _approve(ledger, clock, [note])

    renewed: dict[str, Any] = {}
    async with anyio.create_task_group() as tg:
        tg.start_soon(_loop(ledger, clock, project, [note]).run_once)
        with anyio.fail_after(5):
            await note.started.wait()
        await clock.advance(HEARTBEAT_S)
        await anyio.sleep(0.05)  # let the heartbeat transaction commit
        [renewed] = await _rows(ledger, s.executions)
        note.finish.set()

    assert renewed["lease_expires_at"] == T0 + (HEARTBEAT_S + LEASE_S) * 1_000_000
    [done] = await _rows(ledger, s.executions)
    assert done["state"] == "succeeded"


async def test_shutdown_during_a_send_releases_the_execution_lease(
    ledger: SqlLedger, project: Path
) -> None:
    clock = ControllableClock(T0)
    note = Blocking()
    [execution_id] = await _approve(ledger, clock, [note])

    async with anyio.create_task_group() as tg:
        tg.start_soon(_loop(ledger, clock, project, [note]).run_once)
        with anyio.fail_after(5):
            await note.started.wait()
        tg.cancel_scope.cancel()  # worker shutdown

    [execution] = await _rows(ledger, s.executions)
    assert (execution["state"], execution["lease_owner"]) == ("in_progress", None)
    assert execution["lease_expires_at"] <= T0
    # The receipt-less attempt is reclaimable at once, not after the lease.
    later = ControllableClock(T0 + 1)
    assert await _loop(ledger, later, project, [MockExecutor("note")]).run_once() == execution_id


async def _hang(params: Any, ctx: ExecutionContext) -> Any:
    await anyio.sleep_forever()


async def _broken(params: Any, ctx: ExecutionContext) -> Any:
    raise ValueError("not JSON")


async def _wrong_type(params: Any, ctx: ExecutionContext) -> Any:
    return True


async def _rate_limited(params: Any, ctx: ExecutionContext) -> Any:
    return RetryableFailure("rate limit", retry_after_s=60)


@pytest.mark.parametrize(
    ("check", "error", "wait_s"),
    [
        (_hang, "TimeoutError", 2),
        (_broken, "ValueError: not JSON", 2),
        (_wrong_type, "AttributeError", 2),
        (_rate_limited, "rate limit", 60),
    ],
)
async def test_preconditions_that_cannot_be_evaluated_are_a_counted_retry(
    ledger: SqlLedger,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    check: Any,
    error: str,
    wait_s: int,
) -> None:
    monkeypatch.setenv("NUVARYN_EXECUTOR__CALL_TIMEOUT_S", "0.05")
    clock = ControllableClock(T0)
    note = MockExecutor("note", effect_class="unsafe")
    await _approve(ledger, clock, [note], max_attempts=2)
    monkeypatch.setattr(note, "check_preconditions", check)
    loop = _loop(ledger, clock, project, [note])

    assert await loop.run_once() is not None
    [row] = await _rows(ledger, s.executions)
    assert (row["state"], row["attempt_count"]) == ("pending", 1)
    assert error in row["outcome_reason"]
    assert row["next_retry_at"] == T0 + wait_s * 1_000_000

    await clock.advance(wait_s)
    assert await loop.run_once() is not None
    [row] = await _rows(ledger, s.executions)
    assert (row["state"], row["attempt_count"]) == ("failed", 2)  # the attempt limit applies
    assert note.sends == []


async def test_a_send_without_a_result_is_ambiguous(
    ledger: SqlLedger, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = ControllableClock(T0)
    mail = MockExecutor("mail", effect_class="unsafe")
    await _approve(ledger, clock, [mail])

    async def send(params: Any, ctx: ExecutionContext) -> Any:
        return None

    monkeypatch.setattr(mail, "send", send)

    assert await _loop(ledger, clock, project, [mail]).run_once() is not None

    [row] = await _rows(ledger, s.executions)
    assert row["state"] == "reconciliation_required"  # the effect may have happened
    assert "NoneType" in row["outcome_reason"]


@pytest.mark.parametrize(("outage_s", "state"), [(60, "succeeded"), (200, "in_progress")])
async def test_a_heartbeat_outage_stops_the_step_only_past_the_lease(
    ledger: SqlLedger, project: Path, outage_s: int, state: str
) -> None:
    clock = ControllableClock(T0)
    started, finish = anyio.Event(), anyio.Event()

    class Slow(MockExecutor):
        async def send(self, params: Any, ctx: ExecutionContext) -> SendResult:
            started.set()
            await finish.wait()
            return await super().send(params, ctx)

    note = Slow("note")
    await _approve(ledger, clock, [note])
    flaky = _Flaky(ledger)
    loop = _loop(cast(Any, flaky), clock, project, [note])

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

    [row] = await _rows(ledger, s.executions)
    assert row["state"] == state


@pytest.mark.parametrize("effect", ["idempotent", "reconcilable", "unsafe"])
async def test_a_ledger_error_after_a_confirmed_send_does_not_repeat_the_effect(
    ledger: SqlLedger, project: Path, effect: EffectClass
) -> None:
    clock = ControllableClock(T0)
    note = MockExecutor("note", effect_class=effect)
    await _approve(ledger, clock, [note])
    flaky = _FailsOnce(ledger, "finish_attempt")

    assert await _loop(cast(Any, flaky), clock, project, [note]).run_once() is not None

    assert flaky.failed
    [row] = await _rows(ledger, s.executions)
    assert (row["state"], len(note.sends), note.reconciles) == ("succeeded", 1, [])


async def test_a_shutdown_does_not_lose_the_receipt_of_a_confirmed_send(
    ledger: SqlLedger, project: Path
) -> None:
    clock = ControllableClock(T0)
    async with anyio.create_task_group() as tg:

        class Stopped(MockExecutor):
            async def send(self, params: Any, ctx: ExecutionContext) -> SendResult:
                result = await super().send(params, ctx)
                tg.cancel_scope.cancel()  # the grace period ends right after the answer
                return result

        note = Stopped("note", effect_class="unsafe")
        await _approve(ledger, clock, [note])
        await _loop(ledger, clock, project, [note]).run_once()

    [row] = await _rows(ledger, s.executions)
    assert row["state"] == "succeeded"


async def test_a_numeric_external_reference_is_recorded_as_text(
    ledger: SqlLedger, project: Path
) -> None:
    clock = ControllableClock(T0)
    note = MockExecutor("note")
    note.send_results = [Success(external_ref=cast(Any, 4711))]
    await _approve(ledger, clock, [note])

    await _loop(ledger, clock, project, [note]).run_once()

    [row] = await _rows(ledger, s.executions)
    assert (row["state"], row["external_ref"]) == ("succeeded", "4711")


@pytest.mark.parametrize("ambiguous", [False, True])
async def test_a_plan_of_a_disabled_agent_waits_until_the_agent_is_loaded_again(
    ledger: SqlLedger, project: Path, ambiguous: bool
) -> None:
    clock = ControllableClock(T0)
    sync = MockExecutor("sync", effect_class="reconcilable")
    [execution_id] = await _approve(ledger, clock, [sync])
    if ambiguous:
        sync.send_results.append(Ambiguous("connection reset"))
        assert await _loop(ledger, clock, project, [sync]).run_once() == execution_id
        await clock.advance(BACKOFF_S)

    assert await _loop(ledger, clock, project, []).run_once() is None
    assert (await _rows(ledger, s.executions))[0]["state"] == "pending"

    loop = _loop(ledger, clock, project, [sync])
    while await loop.run_once() is not None:
        await clock.advance(BACKOFF_S * 2)
    assert (await _rows(ledger, s.executions))[0]["state"] == "succeeded"


async def test_the_operator_abandons_a_blocked_plan_and_the_next_one_runs(
    ledger: SqlLedger, project: Path
) -> None:
    clock = ControllableClock(T0)
    mail = MockExecutor("mail", effect_class="unsafe")
    note = MockExecutor("note")
    ids = await _approve(ledger, clock, [mail, note])
    mail.send_results.append(Ambiguous("connection reset"))
    loop = _loop(ledger, clock, project, [mail, note])
    await loop.run_once()

    resolve = ["executions", "resolve", str(ids[0])]
    code, out, _ = run_cli(project, "executions", "list", "--state", "reconciliation_required")
    assert out.split("\t") == [
        str(ids[0]),
        "reconciliation_required",
        "mail",
        "approval 1",
        "connection reset\n",
    ]
    assert run_cli(project, *resolve, "--abandon", "--applied")[0] == 2
    code, out, err = run_cli(project, *resolve, "--abandon", "--reason", "outdated")
    assert (code, out.split()) == (0, [str(ids[0]), "failed"]), err
    assert run_cli(project, *resolve, "--abandon")[0] == 6

    assert await loop.run_once() is None
    assert [r["state"] for r in await _rows(ledger, s.executions)] == [
        "failed",
        "skipped_precondition",
    ]
    assert note.sends == []
    text = run_cli(project, "runs", "show", "1")[1]
    assert "  reason: abandoned by an operator: outdated" in text
    assert "  attempt 1 send -> ambiguous (connection reset)" in text
    assert "  abandoned after attempt 1 by cli:" in text


class _Closes(MockExecutor):
    """Closes an issue whose precondition is that it is open: success makes the check fail."""

    async def check_preconditions(self, params: Any, ctx: ExecutionContext) -> Any:
        return PreconditionResult(not self.sends, "issue is closed")


@pytest.mark.parametrize("failure_between", [False, True])
@pytest.mark.parametrize(
    ("flag", "states"),
    [
        ("--applied", ["succeeded", "succeeded"]),
        ("--not-applied", ["skipped_precondition", "skipped_precondition"]),
    ],
)
async def test_a_false_precondition_after_an_ambiguous_attempt_needs_the_operator(
    ledger: SqlLedger, project: Path, flag: str, states: list[str], failure_between: bool
) -> None:
    clock = ControllableClock(T0)
    close, note = _Closes("close"), MockExecutor("note")
    ids = await _approve(ledger, clock, [close, note])
    close.send_results.append(Ambiguous("response lost"))
    loop = _loop(ledger, clock, project, [close, note])
    await loop.run_once()
    await clock.advance(BACKOFF_S)
    if failure_between:  # a check that cannot be evaluated does not settle the ambiguous send
        flaky = MockExecutor("close")
        flaky.check_preconditions = _rate_limited  # type: ignore[method-assign]
        await _loop(ledger, clock, project, [flaky, note]).run_once()
        await clock.advance(600)

    assert await loop.run_once() == ids[0]
    first, second = await _rows(ledger, s.executions)
    assert (first["state"], second["state"]) == ("reconciliation_required", "pending")
    assert first["outcome_reason"] == (
        "an earlier attempt may have taken effect, now: issue is closed"
    )
    assert len(close.sends) == 1

    assert run_cli(project, "executions", "resolve", str(ids[0]), flag)[0] == 0
    while await loop.run_once() is not None:
        pass
    assert [r["state"] for r in await _rows(ledger, s.executions)] == states
    assert len(close.sends) == 1


@pytest.fixture
async def executed() -> AsyncIterator[list[tuple[int, str]]]:
    """Every (execution id, state) the `action_executed` hook reports."""
    seen: list[tuple[int, str]] = []

    @hooks.on("action_executed")
    async def record(event: hooks.ActionExecuted) -> None:  # pyright: ignore[reportUnusedFunction]
        seen.append((event.execution_id, event.state))

    yield seen
    hooks.reset()


@pytest.mark.parametrize("cause", ["failed", "skipped_precondition"])
async def test_the_hook_reports_the_actions_an_earlier_one_takes_down(
    ledger: SqlLedger, project: Path, executed: list[tuple[int, str]], cause: str
) -> None:
    clock = ControllableClock(T0)
    first = MockExecutor("first", precondition_ok=cause == "failed")
    first.send_results.append(PermanentFailure("gone"))
    ids = await _approve(ledger, clock, [first, MockExecutor("b"), MockExecutor("c")])

    await _loop(ledger, clock, project, [first]).run_once()

    assert executed == [
        (ids[0], cause),
        (ids[1], "skipped_precondition"),
        (ids[2], "skipped_precondition"),
    ]


async def test_the_hook_reports_what_an_operator_ends(
    ledger: SqlLedger, project: Path, executed: list[tuple[int, str]]
) -> None:
    clock = ControllableClock(T0)
    mail = MockExecutor("mail", effect_class="unsafe")
    ids = await _approve(ledger, clock, [mail, MockExecutor("b"), MockExecutor("c")])
    mail.send_results += [Ambiguous("reset"), Ambiguous("reset")]
    service = LedgerApprovalService(ledger, clock, {}, max_attempts=5)
    operator = DeciderIdentity("cli", "t")
    loop = _loop(ledger, clock, project, [mail])
    await loop.run_once()
    await service.resolve_reconciliation(ids[0], "not_applied", operator, None)
    await loop.run_once()
    await service.resolve_reconciliation(ids[0], "applied", operator, None)
    await service.resolve_reconciliation(ids[1], "abandoned", operator, None)

    assert executed == [
        (ids[0], "reconciliation_required"),
        (ids[0], "reconciliation_required"),  # nothing for not_applied: the action goes on
        (ids[0], "succeeded"),
        (ids[1], "failed"),
        (ids[2], "skipped_precondition"),
    ]


@pytest.mark.parametrize("where", ["send", "precondition", "reason"])
async def test_executor_errors_are_stored_short_and_without_configured_secrets(
    ledger: SqlLedger, project: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    monkeypatch.setenv(
        "NUVARYN_INTEGRATIONS__GITHUB", '{"github.com": {"write_token": "canary-write"}}'
    )
    text = "POST https://x.test/?token=canary-write failed " + "x" * 5_000

    class Leaky(MockExecutor):
        async def check_preconditions(self, params: Any, ctx: ExecutionContext) -> Any:
            if where == "precondition":
                raise RuntimeError(text)
            return PreconditionResult(where != "reason", text)

        async def send(self, params: Any, ctx: ExecutionContext) -> SendResult:
            raise RuntimeError(text)

    clock = ControllableClock(T0)
    leaky = Leaky("note")
    await _approve(ledger, clock, [leaky])

    await _loop(ledger, clock, project, [leaky]).run_once()

    [row] = await _rows(ledger, s.executions)
    receipts = await _rows(ledger, s.execution_receipts)
    stored = [row["outcome_reason"], *(r["error"] for r in receipts)]
    assert len(stored) == (1 if where == "reason" else 2)
    for value in stored:
        assert "canary-write" not in value
        assert "token=**********" in value
        assert len(value) <= 500


async def test_a_slow_hook_outlasts_the_heartbeat_of_its_execution(
    ledger: SqlLedger, project: Path
) -> None:
    clock = ControllableClock(T0)
    first = MockExecutor("first")
    first.send_results.append(PermanentFailure("gone"))
    ids = await _approve(ledger, clock, [first, MockExecutor("b"), MockExecutor("c")])
    seen: list[int] = []

    @hooks.on("action_executed")
    async def slow(event: hooks.ActionExecuted) -> None:  # pyright: ignore[reportUnusedFunction]
        await clock.advance(LEASE_S / 2)  # the next heartbeat is due
        await anyio.sleep(0.05)
        seen.append(event.execution_id)

    try:
        await _loop(ledger, clock, project, [first]).run_once()
    finally:
        hooks.reset()

    assert seen == ids


@pytest.mark.parametrize("cause", ["precondition", "lease"])
async def test_a_send_allowed_past_the_limit_that_cannot_start_goes_back_to_the_operator(
    ledger: SqlLedger, project: Path, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    clock = ControllableClock(T0)
    mail = MockExecutor("mail", effect_class="unsafe")
    mail.send_results.append(Ambiguous("reset"))
    ids = await _approve(ledger, clock, [mail, MockExecutor("later")], max_attempts=1)
    service = LedgerApprovalService(ledger, clock, {}, max_attempts=1)
    operator = DeciderIdentity("cli", "t")
    loop = _loop(ledger, clock, project, [mail])
    await loop.run_once()
    await service.resolve_reconciliation(ids[0], "not_applied", operator, None)

    if cause == "precondition":
        with monkeypatch.context() as patch:
            patch.setattr(mail, "check_preconditions", _rate_limited)
            await loop.run_once()
    else:
        ticks = itertools.count(0, 100)  # 100 s of the 120 s lease are gone before the call
        await _loop(ledger, clock, project, [mail], lambda: float(next(ticks))).run_once()

    rows = await _rows(ledger, s.executions)
    assert [r["state"] for r in rows] == ["reconciliation_required", "pending"]
    assert rows[0]["outcome_reason"].startswith("not sent: ")
    assert len(mail.sends) == 1

    await service.resolve_reconciliation(ids[0], "not_applied", operator, None)
    await loop.run_once()
    rows = await _rows(ledger, s.executions)
    assert rows[0]["state"] == "succeeded"
    assert len(mail.sends) == 2


async def test_untyped_values_from_an_executor_are_stored_as_text(
    ledger: SqlLedger, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = ControllableClock(T0)
    odd: Any = ValueError("closed")

    async def refuses(params: Any, ctx: ExecutionContext) -> PreconditionResult:
        return PreconditionResult(False, odd)

    note = MockExecutor("note", effect_class="reconcilable")
    note.send_results.append(Ambiguous(odd))
    note.reconcile_results.append(Applied(cast(Any, 4711)))
    await _approve(ledger, clock, [note, note])
    loop = _loop(ledger, clock, project, [note])

    await loop.run_once()
    await clock.advance(60)
    await loop.run_once()
    monkeypatch.setattr(note, "check_preconditions", refuses)
    await loop.run_once()

    first, second = await _rows(ledger, s.executions)
    assert (first["state"], first["external_ref"]) == ("succeeded", "4711")
    assert (second["state"], second["outcome_reason"]) == ("skipped_precondition", "closed")


@pytest.mark.parametrize(
    ("value", "wait_s"), [("60", 60), ("soon", BACKOFF_S), (float("inf"), BACKOFF_S)]
)
async def test_an_odd_retry_wait_does_not_lose_the_receipt(
    ledger: SqlLedger, project: Path, value: Any, wait_s: int
) -> None:
    clock = ControllableClock(T0)
    mail = MockExecutor("mail", effect_class="unsafe")
    mail.send_results.append(RetryableFailure("429", retry_after_s=value))
    await _approve(ledger, clock, [mail])

    await _loop(ledger, clock, project, [mail]).run_once()

    [row] = await _rows(ledger, s.executions)
    assert (row["state"], row["next_retry_at"]) == ("pending", T0 + wait_s * 1_000_000)
