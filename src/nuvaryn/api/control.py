"""Control API `/api/v1`.

Decisions and resolutions are the same `LedgerApprovalService` calls as the CLI.
"""

# No `from __future__ import annotations`: route annotations reference closure dependencies.
import uuid
from collections.abc import Sequence
from dataclasses import asdict
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import AfterValidator, BaseModel, ConfigDict

from nuvaryn.adapters.ledger.repo import SqlEventInbox, SqlLedger
from nuvaryn.agents.registry import RegistryError, declared_effect_classes
from nuvaryn.api.auth import ApiError, TokenAuth, error_responses
from nuvaryn.api.webhooks import Accepted
from nuvaryn.governance.domain.execution_policy import EffectClass
from nuvaryn.governance.ports import (
    ApprovalConflict,
    ApprovalView,
    DeciderIdentity,
    ExecutionView,
)
from nuvaryn.governance.service import LedgerApprovalService, effective
from nuvaryn.ingestion.domain.events import IncomingEvent, Stored, UnstorablePayload
from nuvaryn.ingestion.domain.work_keys import manual_delivery_id
from nuvaryn.orchestration.ports import ApprovalRow, Clock
from nuvaryn.settings.models import Settings
from nuvaryn.types import LedgerConflict, Micros, bigint


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Decision(_Body):
    decision: Literal["approve", "reject"]
    plan_hash: str
    reason: str | None = None


class Resolution(_Body):
    resolution: Literal["applied", "not_applied", "abandoned"]
    reason: str | None = None


class Dispatch(_Body):
    agent: str
    work_key_fields: dict[str, str] | None = None
    payload: dict[str, Any] | None = None
    idempotency_key: str | None = None


class Page(BaseModel):
    """One keyset page, newest first. `next_cursor`: pass as `cursor` for the next page."""

    items: list[dict[str, Any]]
    next_cursor: int | None


type Json = dict[str, Any]
BigInt = Annotated[int, AfterValidator(bigint)]  # ids and times, 422 beyond 64 bits
Limit = Annotated[int, Query(gt=0, le=500)]


def _page(rows: Sequence[Any], limit: int) -> Json:
    items = [asdict(r) for r in rows]
    return {"items": items, "next_cursor": items[-1]["id"] if len(items) == limit else None}


def control_router(settings: Settings, ledger: SqlLedger, clock: Clock) -> APIRouter:
    auth = TokenAuth(settings.api.tokens)
    read, approve = auth.require("read"), auth.require("approve")
    router = APIRouter(prefix="/api/v1", responses=error_responses(401, 403, 422))
    missing = error_responses(404)
    inbox = SqlEventInbox(ledger, clock)

    def approval_json(row: ApprovalRow) -> Json:
        return asdict(effective(row, clock.now()))

    def service(effect_classes: dict[str, dict[str, EffectClass]]) -> LedgerApprovalService:
        return LedgerApprovalService(
            ledger, clock, effect_classes, max_attempts=settings.executor.max_attempts
        )

    @router.get("/runs", response_model=Page)
    async def list_runs(  # pyright: ignore[reportUnusedFunction]
        _: Annotated[str, Depends(read)],
        agent: str | None = None,
        state: str | None = None,
        work_key: str | None = None,
        since: Annotated[Micros, AfterValidator(bigint)] | None = None,
        cursor: BigInt | None = None,
        limit: Limit = 50,
    ) -> Json:
        async with ledger.reader() as reader:
            rows = await reader.list_runs(
                agent=agent,
                state=state,
                work_key=work_key,
                since=since,
                before=cursor,
                limit=limit,
            )
        return _page(rows, limit)

    @router.get("/runs/{run_id}", responses=missing)
    async def get_run(run_id: BigInt, _: Annotated[str, Depends(read)]) -> Json:  # pyright: ignore[reportUnusedFunction]
        async with ledger.reader() as reader:
            detail = await reader.get_run_detail(run_id)
        return asdict(detail) | {
            "approval": approval_json(detail.approval) if detail.approval else None
        }

    @router.get("/approvals", response_model=Page)
    async def list_approvals(  # pyright: ignore[reportUnusedFunction]
        _: Annotated[str, Depends(read)],
        state: str | None = None,
        agent: str | None = None,
        cursor: BigInt | None = None,
        limit: Limit = 50,
    ) -> Json:
        async with ledger.reader() as reader:
            rows = await reader.list_approvals(
                state=state, agent=agent, before=cursor, limit=limit, now=clock.now()
            )
        page = _page(rows, limit)
        return page | {"items": [approval_json(r) for r in rows]}

    @router.get("/approvals/{approval_id}", responses=missing)
    async def get_approval(approval_id: BigInt, _: Annotated[str, Depends(read)]) -> Json:  # pyright: ignore[reportUnusedFunction]
        async with ledger.reader() as reader:
            return approval_json(await reader.get_approval(approval_id))

    @router.post(
        "/approvals/{approval_id}/decision",
        response_model=ApprovalView,
        responses=error_responses(404, 409, 500),
    )
    async def decide(  # pyright: ignore[reportUnusedFunction]
        approval_id: BigInt, body: Decision, name: Annotated[str, Depends(approve)]
    ) -> Json:
        classes: dict[str, dict[str, EffectClass]] = {}
        if body.decision == "approve":
            async with ledger.reader() as reader:
                agent = (await reader.get_approval(approval_id)).agent_name
            try:
                classes = {agent: declared_effect_classes(settings, agent)}
            except RegistryError as exc:
                raise ApiError(500, "registry_error", str(exc)) from exc
        try:
            decider = DeciderIdentity("api", name)
            view = await service(classes).decide(
                approval_id, body.decision, body.plan_hash, decider, body.reason
            )
        except ApprovalConflict as exc:
            details = {"cause": exc.cause} if exc.cause else None
            message = f"approval {approval_id}: {exc}"
            raise ApiError(409, exc.reason, message, details=details) from exc
        return asdict(view)

    @router.get("/executions", response_model=Page)
    async def list_executions(  # pyright: ignore[reportUnusedFunction]
        _: Annotated[str, Depends(read)],
        state: str | None = None,
        approval_id: BigInt | None = None,
        cursor: BigInt | None = None,
        limit: Limit = 50,
    ) -> Json:
        async with ledger.reader() as reader:
            rows = await reader.list_executions(
                state=state, approval_id=approval_id, before=cursor, limit=limit
            )
        return _page(rows, limit)

    @router.post(
        "/executions/{execution_id}/resolution",
        response_model=ExecutionView,
        responses=error_responses(404, 409),
    )
    async def resolve(  # pyright: ignore[reportUnusedFunction]
        execution_id: BigInt, body: Resolution, name: Annotated[str, Depends(approve)]
    ) -> Json:
        try:
            view = await service({}).resolve_reconciliation(
                execution_id, body.resolution, DeciderIdentity("api", name), body.reason
            )
        except LedgerConflict as exc:
            code = (
                "not_abandonable"
                if body.resolution == "abandoned"
                else "not_reconciliation_required"
            )
            raise ApiError(409, code, str(exc)) from exc
        return asdict(view)

    @router.post("/dispatch", status_code=202, response_model=Accepted)
    async def dispatch(body: Dispatch, _: Annotated[str, Depends(approve)]) -> Json:  # pyright: ignore[reportUnusedFunction]
        now = clock.now()
        # shortcut: only the `key` work-key field reaches the manual work key, like `nvrn dispatch`.
        key = (body.work_key_fields or {}).get("key", "default")
        event = IncomingEvent(
            source="manual",
            source_instance="api",
            delivery_id=manual_delivery_id(body.agent, body.idempotency_key or uuid.uuid4().hex),
            event_type="manual",
            actor=None,
            event_time=now,
            payload={"key": key, "data": body.payload or {}},
            target_agent=body.agent,
            trace_id=uuid.uuid4().hex,
        )
        try:
            result = await inbox.store(event)
        except UnstorablePayload as exc:
            raise ApiError(422, "validation_error", str(exc)) from exc
        return {"event_id": result.id, "duplicate": not isinstance(result, Stored)}

    @router.get("/events/{event_id}", responses=missing)
    async def get_event(event_id: BigInt, _: Annotated[str, Depends(read)]) -> Json:  # pyright: ignore[reportUnusedFunction]
        async with ledger.reader() as reader:
            event, agents = await reader.get_event(event_id)
        return asdict(event) | {"agents": [asdict(a) for a in agents]}

    return router
