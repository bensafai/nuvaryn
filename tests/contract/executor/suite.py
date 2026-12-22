"""Shared `ExecutorAdapter` contract suite.

A module runs it by importing these tests and defining two fixtures: `case`, every adapter with
valid params, and `reconcilable`, the adapters of `reconcilable` actions with their params.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NamedTuple

from nuvaryn.governance.ports import (
    Applied,
    ExecutionContext,
    ExecutorAdapter,
    NotApplied,
    PreconditionResult,
    Success,
)


class Case(NamedTuple):
    adapter: ExecutorAdapter[Any]
    params: Mapping[str, object]


def ctx(key: str = "k" * 32, attempt_no: int = 1) -> ExecutionContext:
    return ExecutionContext(
        idempotency_key=key, attempt_no=attempt_no, plan_hash="sha256:p", deadline=0
    )


async def test_adapter_names_its_action_type(case: Case) -> None:
    assert isinstance(case.adapter.action_type, str)
    assert case.adapter.action_type


async def test_preconditions_are_evaluated(case: Case) -> None:
    result = await case.adapter.check_preconditions(case.params, ctx())

    assert result == PreconditionResult(ok=True)


async def test_send_reports_success_with_an_external_ref(case: Case) -> None:
    result = await case.adapter.send(case.params, ctx())

    assert isinstance(result, Success)
    assert result.external_ref


async def test_reconcile_tells_applied_from_not_applied(reconcilable: Case) -> None:
    adapter, params = reconcilable
    assert isinstance(await adapter.reconcile(params, ctx("a" * 32)), NotApplied)

    sent = await adapter.send(params, ctx("a" * 32))
    reconciled = await adapter.reconcile(params, ctx("a" * 32, attempt_no=2))

    assert isinstance(sent, Success)
    assert reconciled == Applied(sent.external_ref)


async def test_reconcile_is_scoped_to_the_idempotency_key(reconcilable: Case) -> None:
    adapter, params = reconcilable
    await adapter.send(params, ctx("a" * 32))

    assert isinstance(await adapter.reconcile(params, ctx("b" * 32)), NotApplied)
