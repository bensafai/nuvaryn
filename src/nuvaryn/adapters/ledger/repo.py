"""SQL implementation of the ledger ports.

Every claimed-row UPDATE is fenced (`AND fencing_token = :tok`); zero affected rows raise
`StaleFencingToken`. Integrity errors leave a transaction as `LedgerConflict`. Timestamps come only
from the injected `Clock`. Later tasks add the dispatch, claim, settlement and approval writes.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import AsyncGenerator, Collection, Sequence
from contextlib import asynccontextmanager
from typing import Any, Literal, cast

from sqlalchemy import (
    ColumnElement,
    Insert,
    Select,
    Table,
    and_,
    case,
    func,
    literal,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import pending_revisions
from nuvaryn.adapters.ledger.sqlite import READ_ONLY
from nuvaryn.governance.domain.execution_policy import AttemptKind, NextState, open_outcome
from nuvaryn.governance.ports import (
    ClaimedExecution,
    ExecutionChange,
    ExecutionView,
    NewExecution,
    Receipt,
    Resolution,
)
from nuvaryn.ingestion.domain.events import (
    Duplicate,
    IncomingEvent,
    Stored,
    StoreResult,
    UnstorablePayload,
)
from nuvaryn.orchestration.domain.budget import budget_day, call_fits, settle
from nuvaryn.orchestration.domain.retention import PLAN_HOLDING_EXECUTIONS, cutoff
from nuvaryn.orchestration.domain.run_states import (
    TERMINAL,
    RunSnapshot,
    claim,
    end,
    lose_attempt,
    refuse,
)
from nuvaryn.orchestration.domain.work_item import WorkItemRules, WorkItemState, admit, needs_run
from nuvaryn.orchestration.ports import (
    AgentOutcome,
    ApprovalRow,
    AttemptRow,
    Blocked,
    CallRecordRow,
    Claimed,
    ClaimResult,
    Clock,
    ExecutionDetail,
    ExecutionRow,
    LostRun,
    NewRun,
    Nothing,
    PlanRow,
    PruneCounts,
    ReceiptRow,
    ResolutionRow,
    RunDetail,
    RunEndEffects,
    RunResult,
    RunRow,
    RunStateRow,
    TriggerEventRow,
    WorkItemRow,
)
from nuvaryn.runtime.outcome import write_outcome
from nuvaryn.types import (
    BudgetDay,
    BudgetExceeded,
    CallActuals,
    FencedRef,
    LedgerConflict,
    Micros,
    NewCallRecord,
    NotFound,
    StaleFencingToken,
    UsdNanos,
    storable_text,
)


def _columns(table: Table, row_type: type[Any]) -> list[ColumnElement[Any]]:
    return [table.c[f.name] for f in dataclasses.fields(row_type)]


def _row[T](row_type: type[T], mapping: Any) -> T:
    return row_type(**dict(mapping))


def _approvals() -> Select[Any]:
    a, p, r = s.approvals, s.plans, s.runs
    own = [f.name for f in dataclasses.fields(ApprovalRow) if f.name in a.c]
    return (
        select(
            *(a.c[n] for n in own),
            p.c.run_id,
            r.c.agent_name,
            s.work_items.c.work_key,
            p.c.plan_hash,
            p.c.conclusion,
            p.c.content,
        )
        .join(p, p.c.id == a.c.plan_id)
        .join(r, r.c.id == p.c.run_id)
        .join(s.work_items, s.work_items.c.id == a.c.work_item_id)
    )


class SqlLedgerSession:
    """One write transaction (BEGIN IMMEDIATE on SQLite)."""

    def __init__(
        self,
        conn: AsyncConnection,
        clock: Clock,
        rules: WorkItemRules | None = None,
        budget_timezone: str = "UTC",
    ) -> None:
        self._conn = conn
        self._clock = clock
        self._rules = rules or WorkItemRules()
        self._budget_timezone = budget_timezone

    @property
    def connection(self) -> AsyncConnection:
        return self._conn

    async def _fenced_update(
        self, table: Table, ref: FencedRef, *where: ColumnElement[bool], **values: Any
    ) -> None:
        stmt = (
            table.update()
            .where(table.c.id == ref.id, table.c.fencing_token == ref.fencing_token, *where)
            .values(**values)
        )
        result = await self._conn.execute(stmt)
        if result.rowcount == 0:
            raise StaleFencingToken(f"{table.name} {ref.id} token {ref.fencing_token}")

    @property
    def _postgres(self) -> bool:
        return self._conn.dialect.name == "postgresql"

    def insert(self, table: Table) -> Insert:
        return (postgresql.insert if self._postgres else sqlite.insert)(table)

    async def _one[T](self, row_type: type[T], stmt: Select[Any]) -> T | None:
        mapping = (await self._conn.execute(stmt)).mappings().first()
        return None if mapping is None else _row(row_type, mapping)

    # dispatch

    async def next_received_events(self, limit: int, after: int = 0) -> Sequence[TriggerEventRow]:
        e = s.trigger_events
        stmt = (
            select(*_columns(e, TriggerEventRow))
            .where(e.c.state == "received", e.c.id > after)
            .order_by(e.c.id)
            .limit(limit)
        )
        if self._postgres:
            stmt = stmt.with_for_update(skip_locked=True, key_share=True)
        return [_row(TriggerEventRow, m) for m in (await self._conn.execute(stmt)).mappings()]

    async def upsert_work_item(self, agent: str, work_key: str) -> WorkItemRow:
        w = s.work_items
        insert = self.insert(w).values(
            agent_name=agent, work_key=work_key, created_at=self._clock.now()
        )
        await self._conn.execute(
            cast(Any, insert).on_conflict_do_nothing(index_elements=["agent_name", "work_key"])
        )
        stmt = select(*_columns(w, WorkItemRow)).where(
            w.c.agent_name == agent, w.c.work_key == work_key
        )
        if (item := await self._one(WorkItemRow, stmt)) is None:
            raise NotFound(f"work item {agent} {work_key}")  # cannot happen inside one transaction
        return item

    async def bump_pending_version(self, work_item_id: int) -> int:
        w = s.work_items
        stmt = (
            w.update()
            .where(w.c.id == work_item_id)
            .values(pending_version=w.c.pending_version + 1)
            .returning(w.c.pending_version)
        )
        return (await self._conn.execute(stmt)).scalar_one()

    async def active_run(self, work_item_id: int) -> RunRow | None:
        r = s.runs
        stmt = select(*_columns(r, RunRow)).where(
            r.c.work_item_id == work_item_id, text(s.RUN_ACTIVE)
        )
        return await self._one(RunRow, stmt)

    async def create_run(self, spec: NewRun) -> int | None:
        """Insert a queued run. None when `uq_runs_active_work_item` reports a concurrent run."""
        now = self._clock.now()
        values = {f.name: getattr(spec, f.name) for f in dataclasses.fields(spec)}
        actor = values.pop("actor")
        try:
            async with self._conn.begin_nested():
                stmt = s.runs.insert().values(**values, state="queued", created_at=now)
                run_id: int = (await self._conn.execute(stmt.returning(s.runs.c.id))).scalar_one()
        except IntegrityError:
            return None
        await self._conn.execute(
            s.run_state_history.insert().values(
                run_id=run_id, from_state=None, to_state="queued", actor=actor, at=now
            )
        )
        return run_id

    async def record_agent_outcome(self, row: AgentOutcome) -> None:
        await self._conn.execute(s.trigger_event_agents.insert().values(**dataclasses.asdict(row)))

    async def count_run(self, work_item_id: int, day: BudgetDay, runs_today: int) -> None:
        w = s.work_items
        await self._conn.execute(
            w.update().where(w.c.id == work_item_id).values(runs_day=day, runs_today=runs_today)
        )

    async def set_event_outcome(self, event_id: int, state: str, reason: str, at: Micros) -> None:
        e = s.trigger_events
        stmt = (
            e.update()
            .where(e.c.id == event_id, e.c.state == "received")
            .values(state=state, outcome_reason=reason, outcome_at=at)
        )
        if (await self._conn.execute(stmt)).rowcount == 0:
            raise LedgerConflict(f"trigger event {event_id} already has an outcome")

    async def heartbeat_run(self, ref: FencedRef, lease_until: Micros) -> None:
        await self._fenced_update(
            s.runs, ref, s.runs.c.state == "running", lease_expires_at=lease_until
        )

    # claim, lease, settlement

    async def _history(
        self,
        run_id: int,
        from_state: str | None,
        to_state: str,
        actor: str,
        *,
        reason: str | None = None,
        attempt_no: int | None = None,
        fencing_token: int | None = None,
    ) -> None:
        await self._conn.execute(
            s.run_state_history.insert().values(
                run_id=run_id,
                from_state=from_state,
                to_state=to_state,
                reason=reason,
                attempt_no=attempt_no,
                fencing_token=fencing_token,
                actor=actor,
                at=self._clock.now(),
            )
        )

    async def _reserve(self, day: BudgetDay, worst: UsdNanos, cap: UsdNanos) -> bool:
        d = s.budget_days
        ensure = cast(Any, self.insert(d).values(day=day, spent_nanos=0, reserved_nanos=0))
        await self._conn.execute(ensure.on_conflict_do_nothing(index_elements=["day"]))
        stmt = (
            d.update()
            .where(d.c.day == day, d.c.spent_nanos + d.c.reserved_nanos + worst <= cap)
            .values(reserved_nanos=d.c.reserved_nanos + worst)
        )
        return (await self._conn.execute(stmt)).rowcount == 1

    async def claim_next_run(
        self, worker: str, now: Micros, lease_until: Micros, day: BudgetDay, cap: UsdNanos
    ) -> ClaimResult:
        r = s.runs
        stmt = (
            select(*_columns(r, RunRow))
            .where(r.c.state.in_(("queued", "budget_blocked")), r.c.not_before <= now)
            .order_by(r.c.id)
            .limit(1)
        )
        if self._postgres:
            # a run another worker holds is skipped, not waited on. NO KEY
            # UPDATE: foreign key checks on runs.id (KEY SHARE) of a concurrent dispatch must not
            # wait on it, or claim and dispatch deadlock over the work item row.
            stmt = stmt.with_for_update(skip_locked=True, key_share=True)
        if (run := await self._one(RunRow, stmt)) is None:
            return Nothing()
        actor = f"worker:{worker}"
        if run.worst_case_nanos > cap:
            return await self._refuse(run, actor)
        if not await self._reserve(day, run.worst_case_nanos, cap):
            if run.state == "queued":  # a refused retry of a blocked run writes nothing
                blocked = await self._conn.execute(
                    r.update()
                    .where(
                        r.c.id == run.id,
                        r.c.state == "queued",
                        r.c.fencing_token == run.fencing_token,
                    )
                    .values(state="budget_blocked", blocked_day=day)
                )
                if blocked.rowcount != 1:
                    raise LedgerConflict(f"run {run.id} changed during claim")
                await self._history(run.id, "queued", "budget_blocked", actor, reason=day)
            return Blocked(run.id)
        nxt = claim(
            RunSnapshot(run.state, run.attempt_count, run.max_attempts, run.fencing_token),
            reserved=True,
        )
        if run.state == "budget_blocked":
            await self._history(run.id, "budget_blocked", "queued", actor)
        input_version = run.input_version
        if run.started_at is None or input_version is None:
            input_version = await self._freeze_inputs(run)
        claimed = await self._one(
            RunRow,
            r.update()
            .where(r.c.id == run.id, r.c.state == run.state, r.c.fencing_token == run.fencing_token)
            .values(
                state="running",
                attempt_count=nxt.attempt_count,
                fencing_token=nxt.fencing_token,
                lease_owner=worker,
                lease_expires_at=lease_until,
                started_at=run.started_at if run.started_at is not None else now,
                input_version=input_version,
                blocked_day=None,
            )
            .returning(*_columns(r, RunRow)),
        )
        if claimed is None:
            raise LedgerConflict(f"run {run.id} changed during claim")
        if run.started_at is None:  # the cooldown anchor is the first claim only
            await self._conn.execute(
                s.work_items.update()
                .where(s.work_items.c.id == run.work_item_id)
                .values(last_run_started_at=now)
            )
        reservation_id: int = (
            await self._conn.execute(
                s.budget_reservations.insert()
                .values(
                    run_id=run.id,
                    attempt_no=nxt.attempt_count,
                    day=day,
                    reserved_nanos=run.worst_case_nanos,
                    state="held",
                )
                .returning(s.budget_reservations.c.id)
            )
        ).scalar_one()
        await self._history(
            run.id,
            "queued",
            "running",
            actor,
            attempt_no=nxt.attempt_count,
            fencing_token=nxt.fencing_token,
        )
        e = s.trigger_events
        inputs = await self._conn.execute(
            select(*_columns(e, TriggerEventRow))
            .join(s.run_inputs, s.run_inputs.c.event_id == e.c.id)
            .where(s.run_inputs.c.run_id == run.id)
            .order_by(e.c.event_time, e.c.id)
        )
        return Claimed(
            run=claimed,
            attempt_no=nxt.attempt_count,
            fencing_token=nxt.fencing_token,
            reservation_id=reservation_id,
            inputs=[_row(TriggerEventRow, m) for m in inputs.mappings()],
        )

    async def _refuse(self, run: RunRow, actor: str) -> LostRun:
        """End a run no budget day can admit. Its input counts as processed, else the catch-up
        would queue the same run again."""
        nxt = refuse(RunSnapshot(run.state, run.attempt_count, run.max_attempts, run.fencing_token))
        input_version = run.input_version
        if run.started_at is None or input_version is None:
            input_version = await self._freeze_inputs(run)
        r = s.runs
        ended = await self._conn.execute(
            r.update()
            .where(r.c.id == run.id, r.c.state == run.state, r.c.fencing_token == run.fencing_token)
            .values(
                state=nxt.state,
                failure_reason=nxt.failure_reason,
                ended_at=self._clock.now(),
                input_version=input_version,
                blocked_day=None,
            )
        )
        if ended.rowcount != 1:
            raise LedgerConflict(f"run {run.id} changed during claim")
        await self._processed(run.work_item_id, input_version)
        await self._history(run.id, run.state, nxt.state, actor, reason=nxt.failure_reason)
        return LostRun(run.id, nxt.failure_reason)

    async def _processed(self, work_item_id: int, version: int | None) -> None:
        w = s.work_items
        await self._conn.execute(
            w.update().where(w.c.id == work_item_id).values(processed_version=version)
        )

    async def _freeze_inputs(self, run: RunRow) -> int:
        """First claim: freeze the unprocessed events up to the version fixed at the run's creation
        (coalescing disabled), else up to the item's pending version."""
        w, a = s.work_items, s.trigger_event_agents
        item = (
            await self._conn.execute(
                select(w.c.pending_version, w.c.processed_version).where(w.c.id == run.work_item_id)
            )
        ).one()
        version = item.pending_version if run.input_version is None else run.input_version
        events = select(literal(run.id), a.c.event_id).where(
            a.c.work_item_id == run.work_item_id,
            # capped events wait for the catch-up run and are its input
            a.c.outcome.in_(("dispatched", "coalesced", "capped")),
            a.c.item_version > item.processed_version,
            a.c.item_version <= version,
        )
        await self._conn.execute(s.run_inputs.insert().from_select(["run_id", "event_id"], events))
        return version

    async def _running(self, ref: FencedRef) -> RunRow:
        """Lock the run with a fenced no-op write. StaleFencingToken if the claim is lost."""
        r = s.runs
        await self._fenced_update(
            r, ref, r.c.state == "running", lease_expires_at=r.c.lease_expires_at
        )
        if (
            run := await self._one(RunRow, select(*_columns(r, RunRow)).where(r.c.id == ref.id))
        ) is None:
            raise NotFound(f"run {ref.id}")  # cannot happen after the fenced write
        return run

    async def _settle(self, run: RunRow, attempt_no: int) -> UsdNanos:
        """Book the attempt's call records and release its reservation."""
        res, c = s.budget_reservations, s.call_records
        reservation = (
            await self._conn.execute(
                select(res.c.id, res.c.day, res.c.reserved_nanos).where(
                    res.c.run_id == run.id, res.c.attempt_no == attempt_no, res.c.state == "held"
                )
            )
        ).one_or_none()
        if reservation is None:
            return 0
        records = (
            await self._conn.execute(
                select(c).where(c.c.reservation_id == reservation.id).order_by(c.c.id)
            )
        ).all()
        now = self._clock.now()
        # A record closed with an error has no actual cost: it counts at its worst case.
        booked = [
            (rec, rec.actual_nanos if rec.actual_nanos is not None else rec.worst_case_nanos)
            for rec in records
        ]
        total = settle(
            reserved=reservation.reserved_nanos,
            closed_actuals=[n for rec, n in booked if rec.actual_nanos is not None],
            open_worst_cases=[n for rec, n in booked if rec.actual_nanos is None],
        )
        for rec, amount in booked:
            await self._conn.execute(
                s.spend_entries.insert().values(
                    day=reservation.day,
                    run_id=run.id,
                    call_record_id=rec.id,
                    basis="actual" if rec.actual_nanos is not None else "open_worst_case",
                    provider=rec.answered_provider or rec.provider,
                    model=rec.answered_model or rec.model,
                    role=rec.role,
                    usd_nanos=amount,
                    price_snapshot_version=rec.price_snapshot_version,
                    estimated=rec.price_estimated,
                    at=now,
                )
            )
        d = s.budget_days
        await self._conn.execute(
            d.update()
            .where(d.c.day == reservation.day)
            .values(
                spent_nanos=d.c.spent_nanos + total.settled_nanos,
                reserved_nanos=d.c.reserved_nanos - reservation.reserved_nanos,
            )
        )
        settled = await self._conn.execute(
            res.update()
            .where(res.c.id == reservation.id, res.c.state == "held")
            .values(state="settled", settled_nanos=total.settled_nanos, settled_at=now)
        )
        if settled.rowcount == 0:
            raise LedgerConflict(f"reservation {reservation.id} already settled")
        return total.settled_nanos

    async def _lose(self, run: RunRow, actor: str, reason: str) -> LostRun:
        """running → queued while attempts remain, else failed/attempts_exhausted."""
        nxt = lose_attempt(
            RunSnapshot(run.state, run.attempt_count, run.max_attempts, run.fencing_token)
        )
        await self._settle(run, run.attempt_count)
        ref = FencedRef(run.id, run.fencing_token)
        values: dict[str, Any] = {"state": nxt.state, "lease_owner": None, "lease_expires_at": None}
        if nxt.state == "failed":
            values |= {"failure_reason": nxt.failure_reason, "ended_at": self._clock.now()}
        await self._fenced_update(s.runs, ref, s.runs.c.state == "running", **values)
        if nxt.state == "failed":  # else the catch-up retries the same input with fresh attempts
            await self._processed(run.work_item_id, run.input_version)
        await self._history(
            run.id,
            "running",
            nxt.state,
            actor,
            reason=nxt.failure_reason or reason,
            attempt_no=run.attempt_count,
            fencing_token=run.fencing_token,
        )
        return LostRun(run.id, nxt.failure_reason if nxt.state == "failed" else None)

    async def recover_expired_runs(self, now: Micros, limit: int) -> Sequence[LostRun]:
        r = s.runs
        stmt = (
            select(*_columns(r, RunRow))
            .where(r.c.state == "running", r.c.lease_expires_at < now)
            .order_by(r.c.id)
            .limit(limit)
        )
        if self._postgres:
            stmt = stmt.with_for_update(skip_locked=True, key_share=True)
        runs = [_row(RunRow, m) for m in (await self._conn.execute(stmt)).mappings()]
        return [await self._lose(run, "housekeeping:recovery", "lease_expired") for run in runs]

    async def release_run(self, ref: FencedRef, reason: str) -> LostRun:
        run = await self._running(ref)
        return await self._lose(run, f"worker:{run.lease_owner}", reason)

    async def open_call_record(self, ref: FencedRef, rec: NewCallRecord) -> int:
        await self._running(ref)
        res, c = s.budget_reservations, s.call_records
        reserved = (
            await self._conn.execute(
                select(res.c.reserved_nanos).where(
                    res.c.id == rec.reservation_id,
                    res.c.run_id == ref.id,
                    res.c.attempt_no == rec.attempt_no,
                    res.c.state == "held",
                )
            )
        ).scalar_one_or_none()
        if reserved is None:
            raise StaleFencingToken(f"reservation {rec.reservation_id} is not held by this attempt")
        counted = case((c.c.actual_nanos.is_(None), c.c.worst_case_nanos), else_=c.c.actual_nanos)
        used = (
            await self._conn.execute(
                select(func.coalesce(func.sum(counted), 0)).where(
                    c.c.reservation_id == rec.reservation_id
                )
            )
        ).scalar_one()
        if not call_fits(
            closed_actual=used, open_worst=0, worst_case=rec.worst_case_nanos, reserved=reserved
        ):
            raise BudgetExceeded(f"call worst case {rec.worst_case_nanos} exceeds reservation")
        values = dataclasses.asdict(rec)
        del values["run"]
        stmt = c.insert().values(
            **values,
            run_id=ref.id,
            fencing_token=ref.fencing_token,
            state="open",
            opened_at=self._clock.now(),
        )
        return (await self._conn.execute(stmt.returning(c.c.id))).scalar_one()

    async def close_call_record(self, call_id: int, actual: CallActuals) -> None:
        c = s.call_records
        opened = (
            await self._conn.execute(select(c.c.run_id, c.c.fencing_token).where(c.c.id == call_id))
        ).one_or_none()
        if opened is None:
            raise LedgerConflict(f"call record {call_id} does not exist")
        # The record holds the token of the claim that opened it: a lost claim must not close it.
        await self._running(FencedRef(opened.run_id, opened.fencing_token))
        stmt = (
            c.update()
            .where(c.c.id == call_id, c.c.state == "open")
            .values(**dataclasses.asdict(actual), state="closed", closed_at=self._clock.now())
        )
        if (await self._conn.execute(stmt)).rowcount == 0:
            raise LedgerConflict(f"call record {call_id} is not open")

    async def write_run_result(self, ref: FencedRef, result: RunResult) -> RunEndEffects:
        """Fenced run end: settle at actual cost, terminal state, processed version, history,
        plan, and for a proposed plan a pending approval. The plan supersedes older pending ones."""
        run = await self._running(ref)
        nxt = end(
            RunSnapshot(run.state, run.attempt_count, run.max_attempts, run.fencing_token),
            result.state,
            result.failure_reason,
        )
        settled = await self._settle(run, run.attempt_count)
        await self._fenced_update(
            s.runs,
            ref,
            s.runs.c.state == "running",
            state=nxt.state,
            failure_reason=nxt.failure_reason,
            ended_at=self._clock.now(),
            lease_owner=None,
            lease_expires_at=None,
        )
        await self._processed(run.work_item_id, run.input_version)
        plan_id, approval_id, superseded = await self._store_plan(run, result)
        follow_up = await self._follow_up(run, f"worker:{run.lease_owner}")
        await self._history(
            run.id,
            "running",
            nxt.state,
            f"worker:{run.lease_owner}",
            reason=nxt.failure_reason,
            attempt_no=run.attempt_count,
            fencing_token=run.fencing_token,
        )
        return RunEndEffects(
            plan_id, approval_id, superseded, follow_up_run_id=follow_up, settled_nanos=settled
        )

    async def _follow_up(self, run: RunRow, actor: str) -> int | None:
        """Queue a run after `run` when its work item has unprocessed input and the cap allows.

        The new run copies the contract fields of `run`."""
        w = s.work_items
        stmt = select(*_columns(w, WorkItemRow)).where(w.c.id == run.work_item_id)
        item = await self._one(WorkItemRow, stmt)
        if item is None:
            raise NotFound(f"work item {run.work_item_id}")
        state = WorkItemState(
            item.pending_version,
            item.processed_version,
            item.last_run_started_at,
            item.runs_day,
            item.runs_today,
        )
        if not needs_run(state):
            return None
        now = self._clock.now()
        today = budget_day(now, self._budget_timezone)
        if (admission := admit(state, today, now, self._rules)) is None:
            return None  # capped: the catch-up at the next budget day picks it up
        run_id = await self.create_run(
            NewRun(
                work_item_id=run.work_item_id,
                agent_name=run.agent_name,
                contract_hash=run.contract_hash,
                contract_version=run.contract_version,
                worst_case_nanos=run.worst_case_nanos,
                max_attempts=run.max_attempts,
                not_before=admission.not_before,
                trace_id=run.trace_id,
                actor=actor,
                input_version=None if self._rules.coalescing else item.pending_version,
            )
        )
        if run_id is not None:
            await self.count_run(item.id, today, admission.item.runs_today)
        return run_id

    async def _store_plan(
        self, run: RunRow, result: RunResult
    ) -> tuple[int | None, int | None, tuple[int, ...]]:
        if result.plan is None:
            return None, None, ()
        now = self._clock.now()
        p, a = s.plans, s.approvals
        plan_id = (
            await self._conn.execute(
                p.insert()
                .values(run_id=run.id, created_at=now, **dataclasses.asdict(result.plan))
                .returning(p.c.id)
            )
        ).scalar_one()
        # A newer plan replaces an older pending one, also when it says there is nothing to do.
        rows = await self._conn.execute(
            a.update()
            .where(a.c.work_item_id == run.work_item_id, a.c.state == "pending")
            .values(state="expired", expired_reason="superseded", decider="system", decided_at=now)
            .returning(a.c.id)
        )
        superseded = tuple(sorted(rows.scalars()))
        if result.state != "proposed":
            return plan_id, None, superseded
        if result.approval_expires_at is None:
            raise ValueError("a proposed plan needs approval_expires_at")
        approval_id = (
            await self._conn.execute(
                a.insert()
                .values(
                    plan_id=plan_id,
                    work_item_id=run.work_item_id,
                    state="pending",
                    expires_at=result.approval_expires_at,
                    created_at=now,
                )
                .returning(a.c.id)
            )
        ).scalar_one()
        return plan_id, approval_id, superseded

    async def approval(self, approval_id: int) -> ApprovalRow:
        row = await self._one(ApprovalRow, _approvals().where(s.approvals.c.id == approval_id))
        if row is None:
            raise NotFound(f"approval {approval_id}")
        return row

    async def decide_approval(
        self,
        approval_id: int,
        state: Literal["approved", "rejected"],
        plan_hash: str,
        decider: str,
        reason: str | None,
        now: Micros,
        executions: Sequence[NewExecution],
    ) -> None:
        """Guarded CAS and, in the same transaction, every execution."""
        a, p, x = s.approvals, s.plans, s.executions
        current_hash = select(p.c.plan_hash).where(p.c.id == a.c.plan_id).scalar_subquery()
        plan_id = (
            await self._conn.execute(
                a.update()
                .where(
                    a.c.id == approval_id,
                    a.c.state == "pending",
                    a.c.expires_at > now,
                    current_hash == plan_hash,
                )
                .values(
                    state=state,
                    decider=decider,
                    decided_plan_hash=plan_hash,
                    decision_reason=reason,
                    decided_at=now,
                )
                .returning(a.c.plan_id)
            )
        ).scalar_one_or_none()
        if plan_id is None:
            raise LedgerConflict(f"approval {approval_id} is not decidable")
        if executions:
            await self._conn.execute(
                x.insert(),
                [
                    dataclasses.asdict(e)
                    | {
                        "approval_id": approval_id,
                        "plan_id": plan_id,
                        "state": "pending",
                        "next_retry_at": now,
                        "updated_at": now,
                    }
                    for e in executions
                ],
            )

    async def resolve_execution(
        self,
        execution_id: int,
        resolution: Resolution,
        decider: str,
        reason: str | None,
        now: Micros,
    ) -> tuple[ExecutionView, Sequence[ExecutionChange]]:
        """Operator CAS from `reconciliation_required`. `abandoned` also ends an action that waits
        or whose holder is gone, together with every later one of its plan."""
        x, log = s.executions, s.execution_resolutions
        values: dict[str, Any] = {"updated_at": now}
        allowed: ColumnElement[bool] = x.c.state == "reconciliation_required"
        if resolution == "abandoned":
            values |= {
                "state": "failed",
                "outcome_reason": "abandoned by an operator" + (f": {reason}" if reason else ""),
                "lease_owner": None,
                "lease_expires_at": None,
            }
            allowed = or_(
                allowed,
                x.c.state == "pending",
                and_(x.c.state == "in_progress", x.c.lease_expires_at < now),
            )
        else:
            values |= {
                "state": "succeeded" if resolution == "applied" else "pending",
                "resolution": resolution,
                "resolved_by": decider,
                "resolved_at": now,
                "outcome_reason": reason,
            }
        if resolution == "not_applied":
            values["next_retry_at"] = now
        row = (
            await self._conn.execute(
                x.update()
                .where(x.c.id == execution_id, allowed)
                .values(**values)
                .returning(
                    x.c.state,
                    x.c.plan_id,
                    x.c.action_index,
                    x.c.action_type,
                    x.c.attempt_count,
                    x.c.external_ref,
                )
            )
        ).first()
        if row is None:
            found = await self._conn.execute(select(x.c.id).where(x.c.id == execution_id))
            if found.first() is None:
                raise NotFound(f"execution {execution_id}")
            raise LedgerConflict(f"execution {execution_id} cannot be resolved as {resolution}")
        await self._conn.execute(
            log.insert().values(
                execution_id=execution_id,
                attempt_no=row.attempt_count,
                resolution=resolution,
                decider=decider,
                reason=reason,
                resolved_at=now,
            )
        )
        changes: list[ExecutionChange] = []
        if resolution != "not_applied":
            changes.append(
                ExecutionChange(execution_id, row.action_type, row.state, row.external_ref)
            )
        if resolution == "abandoned":
            changes += await self._skip_later(
                row.plan_id, row.action_index, "earlier action abandoned", now
            )
        return ExecutionView(execution_id, row.state, resolution), changes

    async def prune_content(self, now: Micros, days: int, *, dry_run: bool = False) -> PruneCounts:
        """Clears content past retention with the conditions of domain/retention.py.
        Every statement checks `content_pruned_at IS NULL`, so a second run is a no-op."""
        limit = cutoff(now, days)
        r, e, t, p = s.runs, s.trigger_events, s.run_transcripts, s.plans
        old_runs = select(r.c.id).where(r.c.state.in_(TERMINAL), r.c.ended_at <= limit)
        held_item = (
            select(s.trigger_event_agents.c.event_id)
            .join(s.work_items, s.work_items.c.id == s.trigger_event_agents.c.work_item_id)
            .where(
                s.trigger_event_agents.c.event_id == e.c.id,
                s.trigger_event_agents.c.item_version > s.work_items.c.processed_version,
            )
            .exists()
        )
        pending_approval = (
            select(s.approvals.c.id)
            .where(
                s.approvals.c.plan_id == p.c.id,
                s.approvals.c.state == "pending",
                # A dry run leaves the overdue ones pending, which the statement below expires.
                *([s.approvals.c.expires_at > now] if dry_run else []),
            )
            .exists()
        )
        holding_execution = (
            select(s.executions.c.id)
            .where(
                s.executions.c.plan_id == p.c.id,
                s.executions.c.state.in_(PLAN_HOLDING_EXECUTIONS),
            )
            .exists()
        )
        targets: list[tuple[Table, list[ColumnElement[bool]], dict[str, None]]] = [
            (
                e,
                [e.c.outcome_at <= limit, ~held_item],
                {"payload": None},
            ),
            (t, [t.c.run_id.in_(old_runs)], {"messages": None}),
            (
                p,
                [p.c.run_id.in_(old_runs), ~pending_approval, ~holding_execution],
                {"content": None, "conclusion": None},
            ),
        ]
        if not dry_run:
            # Takes the approval's row lock: an approval under way either fails after this or has
            # its executions in place before the plans are checked.
            due = select(p.c.id).where(p.c.run_id.in_(old_runs), p.c.content_pruned_at.is_(None))
            await self._expire_overdue(now, s.approvals.c.plan_id.in_(due))
        counts: list[int] = []
        for table, where, cleared in targets:
            where = [table.c.content_pruned_at.is_(None), *where]
            if dry_run:
                stmt = select(func.count()).select_from(table).where(*where)
                counts.append((await self._conn.execute(stmt)).scalar_one())
            else:
                stmt = update(table).where(*where).values(cleared | {"content_pruned_at": now})
                counts.append((await self._conn.execute(stmt)).rowcount)
        return PruneCounts(*counts)

    async def catch_up_runs(self, limit: int) -> Sequence[int]:
        w, r, other = s.work_items, s.runs, s.runs.alias("other")
        active = (
            select(other.c.id)
            .where(
                other.c.work_item_id == w.c.id,
                other.c.state.in_(("queued", "budget_blocked", "running")),
            )
            .exists()
        )
        latest = select(func.max(other.c.id)).where(other.c.work_item_id == w.c.id)
        stmt = (
            select(*_columns(r, RunRow))
            .select_from(r.join(w, w.c.id == r.c.work_item_id))
            .where(
                r.c.id == latest.scalar_subquery(),
                w.c.pending_version > w.c.processed_version,
                ~active,
            )
            .order_by(w.c.id)
            .limit(limit)
        )
        rows = [_row(RunRow, m) for m in (await self._conn.execute(stmt)).mappings()]
        created = [await self._follow_up(run, "housekeeping:catch_up") for run in rows]
        return [run_id for run_id in created if run_id is not None]

    async def expire_pending_approvals(self, now: Micros) -> Sequence[int]:
        return await self._expire_overdue(now)

    async def _expire_overdue(self, now: Micros, *only: ColumnElement[bool]) -> Sequence[int]:
        a = s.approvals
        rows = await self._conn.execute(
            a.update()
            .where(a.c.state == "pending", a.c.expires_at <= now, *only)
            .values(state="expired", expired_reason="timeout", decider="system", decided_at=now)
            .returning(a.c.id)
        )
        return sorted(rows.scalars())

    async def claim_next_execution(
        self,
        worker: str,
        now: Micros,
        lease_until: Micros,
        *,
        actions: Collection[tuple[str, str]] | None = None,
    ) -> ClaimedExecution | None:
        """Oldest claimable action of an approved plan whose earlier actions all succeeded, once
        every older approved plan of its work item has finished."""
        x, a, p, r = s.executions, s.approvals, s.plans, s.runs
        earlier = x.alias("earlier")
        blocked = (
            select(earlier.c.id)
            .where(
                earlier.c.plan_id == x.c.plan_id,
                earlier.c.action_index < x.c.action_index,
                earlier.c.state != "succeeded",
            )
            .exists()
        )
        older_a, older_x = a.alias("older_a"), x.alias("older_x")
        # An older approval is decided before a newer plan of its work item exists, or superseded.
        older_plan_open = (
            select(older_x.c.id)
            .join(older_a, older_a.c.id == older_x.c.approval_id)
            .where(
                older_a.c.work_item_id == a.c.work_item_id,
                older_a.c.state == "approved",
                older_a.c.id < a.c.id,
                older_x.c.state.in_(PLAN_HOLDING_EXECUTIONS),
            )
            .exists()
        )
        stmt = (
            select(x, p.c.content, p.c.plan_hash, r.c.agent_name)
            .join(a, a.c.id == x.c.approval_id)
            .join(p, p.c.id == x.c.plan_id)
            .join(r, r.c.id == p.c.run_id)
            .where(
                a.c.state == "approved",
                or_(
                    and_(x.c.state == "pending", x.c.next_retry_at <= now),
                    and_(x.c.state == "in_progress", x.c.lease_expires_at < now),
                ),
                ~blocked,
                ~older_plan_open,
            )
            .order_by(x.c.id)
            .limit(1)
        )
        if actions is not None:
            stmt = stmt.where(tuple_(r.c.agent_name, x.c.action_type).in_(list(actions)))
        if self._postgres:
            stmt = stmt.with_for_update(skip_locked=True, key_share=True, of=x)
        row = (await self._conn.execute(stmt)).mappings().first()
        if row is None:
            return None
        token = row["fencing_token"] + 1
        claimed = await self._conn.execute(
            x.update()
            .where(
                x.c.id == row["id"],
                x.c.fencing_token == row["fencing_token"],
                x.c.state == row["state"],
            )
            .values(
                state="in_progress",
                fencing_token=token,
                lease_owner=worker,
                lease_expires_at=lease_until,
                updated_at=now,
            )
        )
        if claimed.rowcount == 0:
            return None  # another executor claimed it first
        t, rc = s.execution_attempts, s.execution_receipts
        history = (
            await self._conn.execute(
                select(t.c.id, t.c.attempt_no, t.c.kind, rc.c.status)
                .outerjoin(rc, rc.c.attempt_id == t.c.id)
                .where(t.c.execution_id == row["id"])
                .order_by(t.c.attempt_no)
            )
        ).all()
        last = history[-1] if history else None
        last_status = None if last is None else last.status
        log = s.execution_resolutions
        resolved_no = (
            await self._conn.execute(
                select(func.max(log.c.attempt_no)).where(log.c.execution_id == row["id"])
            )
        ).scalar_one()
        if last is not None and resolved_no is not None and last.attempt_no <= resolved_no:
            # The operator determined the effect is absent: send, do not reconcile.
            last_status = "reconciled_not_applied"
        action = row["content"]["actions"][row["action_index"]]
        orphan = last if last is not None and last.status is None else None
        return ClaimedExecution(
            ref=FencedRef(row["id"], token),
            agent_name=row["agent_name"],
            action_type=row["action_type"],
            effect_class=row["effect_class"],
            idempotency_key=row["idempotency_key"],
            params=action["params"],
            plan_hash=row["plan_hash"],
            attempt_count=row["attempt_count"],
            max_attempts=row["max_attempts"],
            last_status=last_status,
            orphan_attempt_id=orphan.id if orphan is not None else None,
            orphan_kind=orphan.kind if orphan is not None else None,
            open_outcome=open_outcome([(h.attempt_no, h.status) for h in history], resolved_no),
        )

    async def begin_attempt(
        self, ref: FencedRef, kind: AttemptKind, now: Micros
    ) -> tuple[int, int]:
        x, t = s.executions, s.execution_attempts
        attempt_no = (
            await self._conn.execute(
                x.update()
                .where(
                    x.c.id == ref.id,
                    x.c.fencing_token == ref.fencing_token,
                    x.c.state == "in_progress",
                )
                .values(attempt_count=x.c.attempt_count + 1, updated_at=now)
                .returning(x.c.attempt_count)
            )
        ).scalar_one_or_none()
        if attempt_no is None:
            raise StaleFencingToken(f"executions {ref.id} token {ref.fencing_token}")
        attempt_id = (
            await self._conn.execute(
                t.insert()
                .values(
                    execution_id=ref.id,
                    attempt_no=attempt_no,
                    kind=kind,
                    fencing_token=ref.fencing_token,
                    started_at=now,
                )
                .returning(t.c.id)
            )
        ).scalar_one()
        return attempt_id, attempt_no

    async def finish_attempt(
        self,
        ref: FencedRef,
        attempt_id: int,
        receipt: Receipt,
        state: NextState,
        next_retry_at: Micros | None,
        now: Micros,
    ) -> Sequence[ExecutionChange]:
        values: dict[str, Any] = {
            "state": state,
            "outcome_reason": receipt.error,
            "lease_owner": None,
            "lease_expires_at": None,
            "updated_at": now,
        }
        if receipt.external_ref is not None:
            values["external_ref"] = receipt.external_ref
        if next_retry_at is not None:
            values["next_retry_at"] = next_retry_at
        # Fence first: a stale holder raises StaleFencingToken, not a receipt unique-key conflict.
        await self._fenced_update(
            s.executions, ref, s.executions.c.state == "in_progress", **values
        )
        skipped: Sequence[ExecutionChange] = ()
        if state == "failed":  # the later actions wait for a success that cannot come any more
            x = s.executions
            stmt = select(x.c.plan_id, x.c.action_index).where(x.c.id == ref.id)
            row = (await self._conn.execute(stmt)).one()
            skipped = await self._skip_later(
                row.plan_id, row.action_index, "earlier action failed", now
            )
        await self._conn.execute(
            s.execution_receipts.insert().values(
                attempt_id=attempt_id,
                recorded_at=now,
                status=receipt.status,
                external_ref=receipt.external_ref,
                error=receipt.error,
            )
        )
        return skipped

    async def heartbeat_execution(self, ref: FencedRef, lease_until: Micros) -> None:
        x = s.executions
        await self._fenced_update(x, ref, x.c.state == "in_progress", lease_expires_at=lease_until)

    async def release_execution(self, ref: FencedRef, now: Micros) -> None:
        x = s.executions
        await self._fenced_update(
            x, ref, x.c.state == "in_progress", lease_owner=None, lease_expires_at=now - 1
        )

    async def skip_precondition(
        self, ref: FencedRef, reason: str, now: Micros
    ) -> Sequence[ExecutionChange]:
        x = s.executions
        row = (
            await self._conn.execute(
                x.update()
                .where(
                    x.c.id == ref.id,
                    x.c.fencing_token == ref.fencing_token,
                    x.c.state == "in_progress",
                )
                .values(
                    state="skipped_precondition",
                    outcome_reason=reason,
                    lease_owner=None,
                    lease_expires_at=None,
                    updated_at=now,
                )
                .returning(x.c.plan_id, x.c.action_index)
            )
        ).first()
        if row is None:
            raise StaleFencingToken(f"executions {ref.id} token {ref.fencing_token}")
        return await self._skip_later(
            row.plan_id, row.action_index, "earlier precondition failed", now
        )

    async def require_reconciliation(self, ref: FencedRef, reason: str, now: Micros) -> None:
        x = s.executions
        await self._fenced_update(
            x,
            ref,
            x.c.state == "in_progress",
            state="reconciliation_required",
            outcome_reason=reason,
            lease_owner=None,
            lease_expires_at=None,
            updated_at=now,
        )

    async def _skip_later(
        self, plan_id: int, index: int, reason: str, now: Micros
    ) -> list[ExecutionChange]:
        """End every later pending action of the plan."""
        x = s.executions
        rows = await self._conn.execute(
            x.update()
            .where(x.c.plan_id == plan_id, x.c.action_index > index, x.c.state == "pending")
            .values(state="skipped_precondition", outcome_reason=reason, updated_at=now)
            .returning(x.c.id, x.c.action_type, x.c.state)
        )
        return sorted((ExecutionChange(*row) for row in rows), key=lambda change: change.id)

    async def save_transcript(self, ref: FencedRef, messages_json: bytes) -> None:
        run = await self._running(ref)
        t = s.run_transcripts
        insert = cast(Any, self.insert(t)).values(
            run_id=run.id, attempt_no=run.attempt_count, messages=json.loads(messages_json)
        )
        await self._conn.execute(
            insert.on_conflict_do_update(
                index_elements=["run_id", "attempt_no"], set_={"messages": insert.excluded.messages}
            )
        )

    # process leases

    async def acquire_process_lease(
        self, name: str, owner: str, now: Micros, until: Micros
    ) -> int | None:
        p = s.process_leases
        insert = cast(Any, self.insert(p)).values(
            name=name, owner=owner, fencing_token=1, expires_at=until
        )
        free = or_(p.c.owner.is_(None), p.c.expires_at.is_(None), p.c.expires_at <= now)
        stmt = insert.on_conflict_do_update(
            index_elements=["name"],
            set_={"owner": owner, "fencing_token": p.c.fencing_token + 1, "expires_at": until},
            where=free,
        ).returning(p.c.fencing_token)
        return (await self._conn.execute(stmt)).scalar_one_or_none()

    async def renew_process_lease(self, name: str, token: int, until: Micros) -> bool:
        p = s.process_leases
        stmt = (
            p.update()
            .where(p.c.name == name, p.c.fencing_token == token, p.c.owner.is_not(None))
            .values(expires_at=until)
        )
        return (await self._conn.execute(stmt)).rowcount == 1

    async def release_process_lease(self, name: str, token: int) -> None:
        p = s.process_leases
        await self._conn.execute(
            p.update()
            .where(p.c.name == name, p.c.fencing_token == token)
            .values(owner=None, expires_at=None)
        )


class SqlLedgerReader:
    """Read-only queries for the CLI and the control API."""

    def __init__(self, conn: AsyncConnection) -> None:
        self._conn = conn

    async def _all[T](self, row_type: type[T], stmt: Select[Any]) -> list[T]:
        return [_row(row_type, m) for m in (await self._conn.execute(stmt)).mappings()]

    async def list_runs(
        self,
        *,
        state: str | None = None,
        agent: str | None = None,
        work_key: str | None = None,
        since: Micros | None = None,
        before: int | None = None,
        limit: int = 50,
    ) -> Sequence[RunRow]:
        """Newest first. `before` is the keyset cursor: only runs with a smaller id."""
        stmt = select(*_columns(s.runs, RunRow)).order_by(s.runs.c.id.desc()).limit(limit)
        if since is not None:
            stmt = stmt.where(s.runs.c.created_at >= since)
        if before is not None:
            stmt = stmt.where(s.runs.c.id < before)
        if state is not None:
            stmt = stmt.where(s.runs.c.state == state)
        if agent is not None:
            stmt = stmt.where(s.runs.c.agent_name == agent)
        if work_key is not None:
            items = select(s.work_items.c.id).where(s.work_items.c.work_key == work_key)
            stmt = stmt.where(s.runs.c.work_item_id.in_(items))
        return await self._all(RunRow, stmt)

    async def get_run_detail(self, run_id: int) -> RunDetail:
        runs = await self._all(
            RunRow, select(*_columns(s.runs, RunRow)).where(s.runs.c.id == run_id)
        )
        if not runs:
            raise NotFound(f"run {run_id}")
        h = s.run_state_history
        history = await self._all(
            RunStateRow,
            select(*_columns(h, RunStateRow)).where(h.c.run_id == run_id).order_by(h.c.id),
        )
        e = s.trigger_events
        inputs = await self._all(
            TriggerEventRow,
            select(*_columns(e, TriggerEventRow))
            .join(s.run_inputs, s.run_inputs.c.event_id == e.c.id)
            .where(s.run_inputs.c.run_id == run_id)
            .order_by(e.c.event_time, e.c.id),
        )
        c = s.call_records
        calls = await self._all(
            CallRecordRow,
            select(*_columns(c, CallRecordRow)).where(c.c.run_id == run_id).order_by(c.c.id),
        )
        spend = s.spend_entries
        cost = (
            await self._conn.execute(
                select(func.coalesce(func.sum(spend.c.usd_nanos), 0)).where(
                    spend.c.run_id == run_id
                )
            )
        ).scalar_one()
        plans = await self._all(
            PlanRow, select(*_columns(s.plans, PlanRow)).where(s.plans.c.run_id == run_id)
        )
        approvals = await self._all(ApprovalRow, _approvals().where(s.plans.c.run_id == run_id))
        executions: list[ExecutionDetail] = []
        if approvals:
            a, r = s.execution_attempts, s.execution_receipts
            log = s.execution_resolutions
            found = await self.list_executions(approval_id=approvals[0].id, limit=10**6)
            for execution in reversed(found):  # plan order
                rows = await self._conn.execute(
                    select(
                        a.c.attempt_no,
                        a.c.kind,
                        a.c.fencing_token,
                        a.c.started_at,
                        r.c.status,
                        r.c.external_ref,
                        r.c.error,
                        r.c.recorded_at,
                    )
                    .outerjoin(r, r.c.attempt_id == a.c.id)
                    .where(a.c.execution_id == execution.id)
                    .order_by(a.c.attempt_no)
                )
                attempts = [
                    AttemptRow(
                        m.attempt_no,
                        m.kind,
                        m.fencing_token,
                        m.started_at,
                        None
                        if m.status is None
                        else ReceiptRow(m.status, m.external_ref, m.error, m.recorded_at),
                    )
                    for m in rows
                ]
                resolutions = await self._all(
                    ResolutionRow,
                    select(*_columns(log, ResolutionRow))
                    .where(log.c.execution_id == execution.id)
                    .order_by(log.c.id),
                )
                executions.append(ExecutionDetail(execution, attempts, resolutions))
        return RunDetail(
            run=runs[0],
            history=history,
            inputs=inputs,
            calls=calls,
            cost_nanos=cost,
            plan=plans[0] if plans else None,
            approval=approvals[0] if approvals else None,
            executions=executions,
        )

    async def list_approvals(
        self,
        *,
        state: str | None = None,
        agent: str | None = None,
        run_id: int | None = None,
        before: int | None = None,
        limit: int = 50,
        now: Micros | None = None,
    ) -> Sequence[ApprovalRow]:
        """With `now`, `state` filters on the effective state: pending past expiry is expired."""
        stmt = _approvals().order_by(s.approvals.c.id.desc()).limit(limit)
        if run_id is not None:
            stmt = stmt.where(s.plans.c.run_id == run_id)
        if before is not None:
            stmt = stmt.where(s.approvals.c.id < before)
        if state is not None:
            match = s.approvals.c.state == state
            if now is not None:
                lapsed = and_(s.approvals.c.state == "pending", s.approvals.c.expires_at <= now)
                match = or_(match, lapsed) if state == "expired" else and_(match, ~lapsed)
            stmt = stmt.where(match)
        if agent is not None:
            stmt = stmt.where(s.runs.c.agent_name == agent)
        return await self._all(ApprovalRow, stmt)

    async def get_approval(self, approval_id: int) -> ApprovalRow:
        rows = await self._all(ApprovalRow, _approvals().where(s.approvals.c.id == approval_id))
        if not rows:
            raise NotFound(f"approval {approval_id}")
        return rows[0]

    async def get_event(self, event_id: int) -> tuple[TriggerEventRow, Sequence[AgentOutcome]]:
        """The event and its per-agent dispatch outcomes."""
        e, a = s.trigger_events, s.trigger_event_agents
        rows = await self._all(
            TriggerEventRow, select(*_columns(e, TriggerEventRow)).where(e.c.id == event_id)
        )
        if not rows:
            raise NotFound(f"event {event_id}")
        agents = await self._all(
            AgentOutcome,
            select(*_columns(a, AgentOutcome))
            .where(a.c.event_id == event_id)
            .order_by(a.c.agent_name),
        )
        return rows[0], agents

    async def list_events(
        self, *, state: str | None = None, limit: int = 50
    ) -> Sequence[TriggerEventRow]:
        e = s.trigger_events
        stmt = select(*_columns(e, TriggerEventRow)).order_by(e.c.id.desc()).limit(limit)
        if state is not None:
            stmt = stmt.where(e.c.state == state)
        return await self._all(TriggerEventRow, stmt)

    async def list_executions(
        self,
        *,
        state: str | None = None,
        approval_id: int | None = None,
        before: int | None = None,
        limit: int = 50,
    ) -> Sequence[ExecutionRow]:
        """Newest first. `before` is the keyset cursor: only executions with a smaller id."""
        x = s.executions
        stmt = select(*_columns(x, ExecutionRow)).order_by(x.c.id.desc()).limit(limit)
        if before is not None:
            stmt = stmt.where(x.c.id < before)
        if state is not None:
            stmt = stmt.where(x.c.state == state)
        if approval_id is not None:
            stmt = stmt.where(x.c.approval_id == approval_id)
        return await self._all(ExecutionRow, stmt)


class SqlLedger:
    def __init__(
        self,
        engine: AsyncEngine,
        clock: Clock,
        *,
        work_item_rules: WorkItemRules | None = None,
        budget_timezone: str = "UTC",
    ) -> None:
        self.engine = engine
        self._clock = clock
        self._rules = work_item_rules or WorkItemRules()
        self._budget_timezone = budget_timezone

    @property
    def dialect(self) -> Literal["sqlite", "postgresql"]:
        return cast(Literal["sqlite", "postgresql"], self.engine.dialect.name)

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[SqlLedgerSession]:
        try:
            async with self.engine.begin() as conn:
                yield SqlLedgerSession(conn, self._clock, self._rules, self._budget_timezone)
        except IntegrityError as exc:
            raise LedgerConflict(str(exc.orig)) from exc

    @asynccontextmanager
    async def reader(self) -> AsyncGenerator[SqlLedgerReader]:
        async with self.engine.connect() as raw:
            conn = await raw.execution_options(**{READ_ONLY: True})
            async with conn.begin():
                yield SqlLedgerReader(conn)

    async def pending_migrations(self) -> Sequence[str]:
        return await pending_revisions(self.engine)


class SqlEventInbox:
    """`EventInbox` on `uq_trigger_events_source_delivery_id`."""

    def __init__(self, ledger: SqlLedger, clock: Clock) -> None:
        self._ledger = ledger
        self._clock = clock

    async def store(self, event: IncomingEvent) -> StoreResult:
        e = s.trigger_events
        try:
            payload = json.dumps(dict(event.payload), ensure_ascii=False, allow_nan=False)
            stored = json.loads(storable_text(payload))
        except (ValueError, RecursionError) as exc:
            raise UnstorablePayload(f"payload is not storable JSON: {exc}") from exc
        values = {f.name: getattr(event, f.name) for f in dataclasses.fields(event)} | {
            "payload": stored,
            "received_at": self._clock.now(),
            "state": "received",
        }
        async with self._ledger.transaction() as session:
            insert = session.insert(e).values(**values)
            stmt = (
                cast(Any, insert)
                .on_conflict_do_nothing(index_elements=["source", "delivery_id"])
                .returning(e.c.id)
            )
            new_id = (await session.connection.execute(stmt)).scalar_one_or_none()
            if new_id is None:
                existing = select(e.c.id).where(
                    e.c.source == event.source, e.c.delivery_id == event.delivery_id
                )
                return Duplicate((await session.connection.execute(existing)).scalar_one())
        return Stored(new_id)


class SqlMeteringSink:
    """`MeteringSink` writing call records, one short transaction each, retried in an outage."""

    def __init__(self, ledger: SqlLedger) -> None:
        self._ledger = ledger

    async def open(self, rec: NewCallRecord) -> int:
        async def write() -> int:
            async with self._ledger.transaction() as session:
                return await session.open_call_record(rec.run, rec)

        return await write_outcome(write)

    async def close(self, call_id: int, actual: CallActuals) -> None:
        async def write() -> None:
            async with self._ledger.transaction() as session:
                await session.close_call_record(call_id, actual)

        await write_outcome(write)
