"""Seed one valid row in every 1.1 table, linked by foreign keys. Tests mutate copies of it.

`queue_run` queues a run through the dispatch writes, for tests of the later protocol steps.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.orchestration.ports import AgentOutcome, NewRun

T0 = 1_700_000_000_000_000
DAY = "2026-12-16"

ROWS: dict[str, dict[str, Any]] = {
    "trigger_events": {
        "id": 1,
        "source": "manual",
        "source_instance": "manual",
        "delivery_id": "d-1",
        "event_type": "manual",
        "actor": None,
        "event_time": T0,
        "received_at": T0,
        "target_agent": "hello",
        "payload": {"k": "v"},
        "state": "received",
        "trace_id": "t-1",
    },
    "work_items": {
        "id": 1,
        "agent_name": "hello",
        "work_key": "hello:manual/1",
        "pending_version": 1,
        "processed_version": 0,
        "runs_today": 1,
        "runs_day": DAY,
        "created_at": T0,
    },
    "runs": {
        "id": 1,
        "work_item_id": 1,
        "agent_name": "hello",
        "state": "running",
        "contract_hash": "sha256:x",
        "contract_version": "1",
        "worst_case_nanos": 1_000,
        "max_attempts": 3,
        "attempt_count": 1,
        "fencing_token": 1,
        "lease_owner": "w-1",
        "lease_expires_at": T0 + 120_000_000,
        "not_before": T0,
        "input_version": 1,
        "trace_id": "t-1",
        "created_at": T0,
        "started_at": T0,
    },
    "trigger_event_agents": {
        "event_id": 1,
        "agent_name": "hello",
        "work_key": "hello:manual/1",
        "work_item_id": 1,
        "item_version": 1,
        "outcome": "dispatched",
        "reason": "new run",
        "run_id": 1,
    },
    "run_inputs": {"run_id": 1, "event_id": 1},
    "run_state_history": {
        "id": 1,
        "run_id": 1,
        "from_state": None,
        "to_state": "queued",
        "actor": "dispatcher:1",
        "at": T0,
    },
    "run_transcripts": {"run_id": 1, "attempt_no": 1, "messages": []},
    "budget_days": {"day": DAY, "spent_nanos": 0, "reserved_nanos": 1_000},
    "budget_reservations": {
        "id": 1,
        "run_id": 1,
        "attempt_no": 1,
        "day": DAY,
        "reserved_nanos": 1_000,
        "state": "held",
    },
    "call_records": {
        "id": 1,
        "run_id": 1,
        "attempt_no": 1,
        "reservation_id": 1,
        "fencing_token": 1,
        "kind": "inference",
        "role": "default",
        "chain_index": 0,
        "provider": "test",
        "model": "test",
        "state": "closed",
        "output_ceiling_tokens": 100,
        "input_tokens_bound": 10,
        "input_bound_method": "utf8_bytes",
        "worst_case_nanos": 500,
        "actual_nanos": 100,
        "ceiling_breached": False,
        "price_snapshot_version": "v",
        "price_estimated": False,
        "opened_at": T0,
        "closed_at": T0,
    },
    "spend_entries": {
        "id": 1,
        "day": DAY,
        "run_id": 1,
        "call_record_id": 1,
        "basis": "actual",
        "provider": "test",
        "model": "test",
        "role": "default",
        "usd_nanos": 100,
        "price_snapshot_version": "v",
        "estimated": False,
        "at": T0,
    },
    "plans": {
        "id": 1,
        "run_id": 1,
        "schema_version": "1",
        "plan_hash": "sha256:p",
        "action_count": 1,
        "content": {"actions": []},
        "created_at": T0,
    },
    "approvals": {
        "id": 1,
        "plan_id": 1,
        "work_item_id": 1,
        "state": "approved",
        "expires_at": T0 + 1,
        "decider": "cli:ben",
        "decided_plan_hash": "sha256:p",
        "decided_at": T0,
        "created_at": T0,
    },
    "executions": {
        "id": 1,
        "approval_id": 1,
        "plan_id": 1,
        "action_index": 0,
        "action_type": "label",
        "effect_class": "idempotent",
        "idempotency_key": "k" * 32,
        "state": "succeeded",
        "attempt_count": 1,
        "max_attempts": 5,
        "next_retry_at": T0,
        "fencing_token": 1,
        "updated_at": T0,
    },
    "execution_attempts": {
        "id": 1,
        "execution_id": 1,
        "attempt_no": 1,
        "kind": "send",
        "fencing_token": 1,
        "started_at": T0,
    },
    "execution_receipts": {
        "id": 1,
        "attempt_id": 1,
        "status": "success",
        "recorded_at": T0,
    },
    "execution_resolutions": {
        "id": 1,
        "execution_id": 1,
        "attempt_no": 1,
        "resolution": "applied",
        "decider": "cli:ben",
        "resolved_at": T0,
    },
}

# Insert order respects foreign keys.
ORDER = [
    "trigger_events",
    "work_items",
    "runs",
    "trigger_event_agents",
    "run_inputs",
    "run_state_history",
    "run_transcripts",
    "budget_days",
    "budget_reservations",
    "call_records",
    "spend_entries",
    "plans",
    "approvals",
    "executions",
    "execution_attempts",
    "execution_receipts",
    "execution_resolutions",
]


async def seed_all(conn: AsyncConnection) -> None:
    for name in ORDER:
        await conn.execute(s.metadata.tables[name].insert().values(**ROWS[name]))


async def queue_run(
    ledger: SqlLedger, key: str, *, worst: int, max_attempts: int = 3, delivery: str | None = None
) -> int:
    """Store one manual event and queue its run the way the dispatcher does."""
    async with ledger.transaction() as session:
        conn = session.connection
        event_id = (
            await conn.execute(
                s.trigger_events.insert()
                .values(
                    source="manual",
                    source_instance="manual",
                    delivery_id=delivery or key,
                    event_type="manual",
                    event_time=T0,
                    received_at=T0,
                    target_agent="hello",
                    payload={"key": key},
                    state="dispatched",
                    outcome_reason="new",
                    outcome_at=T0,
                    trace_id=f"t-{key}",
                )
                .returning(s.trigger_events.c.id)
            )
        ).scalar_one()
        item = await session.upsert_work_item("hello", f"hello:manual/{key}")
        version = await session.bump_pending_version(item.id)
        run_id = await session.create_run(
            NewRun(
                work_item_id=item.id,
                agent_name="hello",
                contract_hash="sha256:c",
                contract_version="1",
                worst_case_nanos=worst,
                max_attempts=max_attempts,
                not_before=T0,
                trace_id=f"t-{key}",
                actor="dispatcher:test",
            )
        )
        assert run_id is not None
        await session.record_agent_outcome(
            AgentOutcome(
                event_id, "hello", item.work_key, item.id, version, "dispatched", "new", run_id
            )
        )
        return run_id
