"""Both GitHub executors survive a worker death or a lost response at every step without a duplicate
on GitHub, also with racing decisions and workers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import pytest

from nuvaryn.adapters.github.executors import GitHubCommentExecutor, GitHubLabelExecutor
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import SimulatedCrash
from nuvaryn.governance.domain.approval import ApprovalConflict
from nuvaryn.governance.domain.execution_policy import EffectClass
from nuvaryn.governance.domain.plan_hash import plan_hash
from nuvaryn.governance.executor_loop import ExecutorLoop
from nuvaryn.governance.ports import DeciderIdentity
from nuvaryn.governance.service import LedgerApprovalService
from nuvaryn.orchestration.ports import Claimed, NewPlan, RunResult
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.github import FakeGitHub, FakeIssue
from nuvaryn.types import FencedRef

from .test_executor_protocol import (
    _rows,  # pyright: ignore[reportPrivateUsage]
    _settings,  # pyright: ignore[reportPrivateUsage]
    ledger,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from .test_run_limits import T0, _contract, _queue  # pyright: ignore[reportPrivateUsage]

ISSUE: dict[str, Any] = {"repo": "o/r", "number": 1}
type Step = Callable[..., Awaitable[Any]]


def _crash_once(step: Step, *, after: bool, armed: set[str]) -> Step:
    """STEP, but the worker dies once before or after it."""

    async def crashing(*args: Any) -> Any:
        result = await step(*args) if after else None
        if armed:
            armed.clear()
            raise SimulatedCrash(step.__name__)
        return result if after else await step(*args)

    return crashing


@pytest.mark.parametrize(
    "points",
    [
        [("check_preconditions", True)],  # before the attempt is committed
        [("send", False)],  # after that commit, before the request
        [("send", True)],  # after the response, before the receipt
        [("send", True), ("reconcile", False)],
        [],  # the worker lives, but the response to the request is lost
    ],
    ids=["before_attempt", "before_send", "after_send", "during_reconcile", "lost_response"],
)
@pytest.mark.parametrize("racing", [False, True], ids=["one_worker", "racing"])
@pytest.mark.parametrize(
    ("executor_type", "effect", "params"),
    [
        (GitHubLabelExecutor, "idempotent", ISSUE | {"labels": ["bug"]}),
        (GitHubCommentExecutor, "reconcilable", ISSUE | {"body": "Looks like #2."}),
    ],
)
async def test_a_crash_at_any_step_leaves_one_effect(
    ledger: SqlLedger,  # noqa: F811
    project: Path,
    executor_type: type[GitHubLabelExecutor] | type[GitHubCommentExecutor],
    effect: EffectClass,
    params: dict[str, Any],
    points: list[tuple[str, bool]],
    racing: bool,
) -> None:
    github = FakeGitHub()
    github.repo("o/r", ["bug"], [FakeIssue(1, "Crash")])
    executor = executor_type({"github.com": github.client("write-token")})
    if not points:
        github.lose_response |= {"labels", "comments"}
    for name, after in points:
        step = _crash_once(getattr(executor, name), after=after, armed={"x"})
        setattr(executor, name, step)
    clock = ControllableClock(T0)
    contract, kind = _contract(), executor.action_type
    await _queue(ledger, contract, "manual")
    async with ledger.transaction() as session:
        claimed = await session.claim_next_run("w-1", T0, T0 + 10**9, "2027-01-15", 10**12)
    assert isinstance(claimed, Claimed)
    actions = [{"type": kind, "params": params}]
    plan = NewPlan("1", plan_hash("1", actions), 1, "c", {"conclusion": "c", "actions": actions})
    result = RunResult("proposed", claimed.attempt_no, plan=plan, approval_expires_at=T0 + 10**12)
    async with ledger.transaction() as session:
        ref = FencedRef(claimed.run.id, claimed.fencing_token)
        effects = await session.write_run_result(ref, result)
    assert effects.approval_id is not None
    service = LedgerApprovalService(ledger, clock, {contract.name: {kind: effect}}, max_attempts=5)
    operator = DeciderIdentity("cli", "t")
    approval_id = effects.approval_id
    loops = [
        ExecutorLoop(
            ledger,
            clock,
            {contract.name: {kind: executor}},
            worker_id=f"x-{n}",
            settings=_settings(project),
            monotonic=lambda: 0.0,
        )
        for n in range(2 if racing else 1)
    ]
    conflicts = crashes = 0

    async def decide() -> None:
        nonlocal conflicts
        try:
            await service.decide(approval_id, "approve", plan.plan_hash, operator, None)
        except ApprovalConflict:
            conflicts += 1

    async def work(loop: ExecutorLoop) -> None:
        nonlocal crashes
        try:
            await loop.run_once()
        except SimulatedCrash:
            crashes += 1

    async with anyio.create_task_group() as tg:
        for _ in loops:
            tg.start_soon(decide)
    assert conflicts == len(loops) - 1
    for _ in range(8):
        async with anyio.create_task_group() as tg:
            for loop in loops:
                tg.start_soon(work, loop)
        await clock.advance(600)  # past the lease and every backoff

    [execution] = await _rows(ledger, s.executions)
    assert execution["state"] == "succeeded"
    if executor_type is GitHubCommentExecutor:
        assert crashes == len(points)
        assert len(github.comments[("o/r", 1)]) == 1
    else:
        assert crashes == min(len(points), 1)  # an idempotent action never reconciles
        issue = await github.client("write-token").get("/repos/o/r/issues/1")
        assert [label["name"] for label in issue.json()["labels"]] == ["bug"]
