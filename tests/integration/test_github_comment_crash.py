"""A GitHub comment whose worker dies after the POST is not posted twice.

The comment executor is `reconcilable`: after the lease expires the next worker reconciles by
the hidden idempotency-key marker instead of sending again.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from nuvaryn.adapters.github.executors import GitHubCommentExecutor
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import SimulatedCrash
from nuvaryn.governance.domain.plan_hash import plan_hash
from nuvaryn.governance.executor_loop import ExecutorLoop
from nuvaryn.governance.ports import DeciderIdentity, ExecutionContext, SendResult
from nuvaryn.governance.service import LedgerApprovalService
from nuvaryn.orchestration.ports import Claimed, NewPlan, RunResult
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.github import FakeGitHub, FakeIssue
from nuvaryn.types import FencedRef

from .test_executor_protocol import (  # pyright: ignore[reportPrivateUsage]
    LEASE_S,
    _rows,  # pyright: ignore[reportPrivateUsage]
    _settings,  # pyright: ignore[reportPrivateUsage]
    ledger,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from .test_run_limits import T0, _contract, _queue  # pyright: ignore[reportPrivateUsage]

COMMENT = {"repo": "o/r", "number": 1, "body": "Looks like a duplicate of #2."}


class CrashAfterPost(GitHubCommentExecutor):
    """The worker dies once after GitHub answered and before the receipt is written."""

    crashed = False

    async def send(self, params: Mapping[str, object], ctx: ExecutionContext) -> SendResult:
        result = await super().send(params, ctx)
        if not self.crashed:
            self.crashed = True
            raise SimulatedCrash("after the POST")
        return result


async def _approved_comment(ledger: SqlLedger, clock: ControllableClock) -> int:  # noqa: F811
    contract = _contract()
    await _queue(ledger, contract, "manual")
    async with ledger.transaction() as session:
        claimed = await session.claim_next_run("w-1", T0, T0 + 10**9, "2027-01-15", 10**12)
    assert isinstance(claimed, Claimed)
    actions = [{"type": "github_comment", "params": COMMENT}]
    plan = NewPlan("1", plan_hash("1", actions), 1, "c", {"conclusion": "c", "actions": actions})
    result = RunResult("proposed", claimed.attempt_no, plan=plan, approval_expires_at=T0 + 10**12)
    async with ledger.transaction() as session:
        effects = await session.write_run_result(
            FencedRef(claimed.run.id, claimed.fencing_token), result
        )
    assert effects.approval_id is not None
    service = LedgerApprovalService(
        ledger, clock, {contract.name: {"github_comment": "reconcilable"}}, max_attempts=5
    )
    await service.decide(
        effects.approval_id, "approve", plan.plan_hash, DeciderIdentity("cli", "t"), None
    )
    [execution] = await _rows(ledger, s.executions)
    return execution["id"]


async def test_a_crash_after_the_post_leaves_exactly_one_comment(
    ledger: SqlLedger,  # noqa: F811
    project: Path,
) -> None:
    github = FakeGitHub()
    github.repo("o/r", ["bug"], [FakeIssue(1, "Crash")])
    comment = CrashAfterPost({"github.com": github.client("write-token")})
    clock = ControllableClock(T0)
    execution_id = await _approved_comment(ledger, clock)

    def loop(at: ControllableClock) -> ExecutorLoop:
        return ExecutorLoop(
            ledger,
            at,
            {"limited": {"github_comment": comment}},
            worker_id="x-1",
            settings=_settings(project),
            monotonic=lambda: 0.0,
        )

    with pytest.raises(SimulatedCrash):
        await loop(clock).run_once()
    assert len(github.posts("comments")) == 1

    after_lease = ControllableClock(T0 + (LEASE_S + 1) * 1_000_000)
    assert await loop(after_lease).run_once() == execution_id  # closes the orphaned attempt
    later = ControllableClock(T0 + (LEASE_S + 60) * 1_000_000)
    assert await loop(later).run_once() == execution_id  # reconciles by the marker

    assert len(github.posts("comments")) == 1
    assert len(github.comments[("o/r", 1)]) == 1
    [execution] = await _rows(ledger, s.executions)
    assert execution["state"] == "succeeded"
