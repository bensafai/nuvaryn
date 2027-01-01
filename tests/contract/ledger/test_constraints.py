"""Named CHECK and UNIQUE constraints of the ledger schema reject violating writes."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import CheckConstraint, Index, UniqueConstraint
from sqlalchemy.exc import IntegrityError

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.types import LedgerConflict

from .seed import ROWS, seed_all

# (table, UPDATE values on the seeded row, constraint name)
CHECK_CASES: list[tuple[str, dict[str, Any], str]] = [
    ("trigger_events", {"source": "email"}, "ck_trigger_events_source"),
    ("trigger_events", {"state": "bogus"}, "ck_trigger_events_state"),
    ("trigger_events", {"state": "dispatched"}, "ck_trigger_events_outcome"),
    ("trigger_event_agents", {"outcome": "dropped_unbound"}, "ck_trigger_event_agents_outcome"),
    ("work_items", {"processed_version": 5}, "ck_work_items_versions"),
    ("runs", {"state": "bogus"}, "ck_runs_state"),
    ("runs", {"state": "failed"}, "ck_runs_failure_reason"),
    ("runs", {"attempt_count": 4}, "ck_runs_attempts"),
    ("budget_days", {"spent_nanos": -1}, "ck_budget_days_non_negative"),
    ("budget_reservations", {"state": "released"}, "ck_budget_reservations_state"),
    ("call_records", {"kind": "chat"}, "ck_call_records_kind"),
    ("call_records", {"state": "half"}, "ck_call_records_state"),
    ("call_records", {"actual_nanos": None}, "ck_call_records_actual"),
    ("call_records", {"input_bound_method": "guess"}, "ck_call_records_input_bound_method"),
    ("spend_entries", {"basis": "guess"}, "ck_spend_entries_basis"),
    ("approvals", {"state": "bogus"}, "ck_approvals_state"),
    ("approvals", {"expired_reason": "bored"}, "ck_approvals_expired_reason"),
    ("approvals", {"state": "expired"}, "ck_approvals_expired_reason_iff"),
    ("approvals", {"decided_plan_hash": None}, "ck_approvals_decided"),
    ("executions", {"effect_class": "maybe"}, "ck_executions_effect_class"),
    ("executions", {"state": "bogus"}, "ck_executions_state"),
    ("executions", {"resolution": "perhaps"}, "ck_executions_resolution"),
    ("execution_attempts", {"kind": "poke"}, "ck_execution_attempts_kind"),
    ("execution_receipts", {"status": "fine"}, "ck_execution_receipts_status"),
    ("execution_resolutions", {"resolution": "x"}, "ck_execution_resolutions_resolution"),
]

# (table, overrides for a copy of the seeded row, constraint name)
UNIQUE_CASES: list[tuple[str, dict[str, Any], str]] = [
    ("trigger_events", {"id": 2}, "uq_trigger_events_source_delivery_id"),
    ("work_items", {"id": 2}, "uq_work_items_agent_name_work_key"),
    ("runs", {"id": 2, "state": "queued"}, "uq_runs_active_work_item"),
    ("budget_reservations", {"id": 2}, "uq_budget_reservations_run_id_attempt_no"),
    ("spend_entries", {"id": 2}, "uq_spend_entries_call_record_id"),
    ("plans", {"id": 2}, "uq_plans_run_id"),
    ("approvals", {"id": 2}, "uq_approvals_plan_id"),
    ("executions", {"id": 2, "action_index": 1}, "uq_executions_idempotency_key"),
    ("executions", {"id": 2, "idempotency_key": "x" * 32}, "uq_executions_plan_id_action_index"),
    ("execution_attempts", {"id": 2}, "uq_execution_attempts_execution_id_attempt_no"),
    ("execution_receipts", {"id": 2}, "uq_execution_receipts_attempt_id"),
]


def _check_names() -> set[str]:
    return {
        str(c.name)
        for t in s.metadata.tables.values()
        for c in t.constraints
        if isinstance(c, CheckConstraint)
    }


def _unique_names() -> set[str]:
    names = {
        str(c.name)
        for t in s.metadata.tables.values()
        for c in t.constraints
        if isinstance(c, UniqueConstraint)
    }
    names |= {str(i.name) for t in s.metadata.tables.values() for i in t.indexes if i.unique}
    return names


def test_every_named_constraint_has_a_case() -> None:
    assert _check_names() == {c for _, _, c in CHECK_CASES}
    assert _unique_names() == {c for _, _, c in UNIQUE_CASES}


def test_constraint_names_follow_the_convention() -> None:
    prefixes = {CheckConstraint: "ck_", UniqueConstraint: "uq_"}
    for table in s.metadata.tables.values():
        for c in table.constraints:
            for kind, prefix in prefixes.items():
                if isinstance(c, kind):
                    assert str(c.name).startswith(f"{prefix}{table.name}_"), c.name
        for idx in table.indexes:
            assert isinstance(idx, Index)
            prefix = "uq_" if idx.unique else "ix_"
            assert str(idx.name).startswith(f"{prefix}{table.name}_"), idx.name


@pytest.mark.parametrize(("table", "values", "name"), CHECK_CASES, ids=[c for *_, c in CHECK_CASES])
async def test_check_violation_fails(
    ledger: SqlLedger, table: str, values: dict[str, Any], name: str
) -> None:
    async with ledger.engine.begin() as conn:
        await seed_all(conn)
    with pytest.raises((IntegrityError, LedgerConflict), match=name):
        async with ledger.engine.begin() as conn:
            await conn.execute(s.metadata.tables[table].update().values(**values))


@pytest.mark.parametrize(
    ("table", "overrides", "name"), UNIQUE_CASES, ids=[c for *_, c in UNIQUE_CASES]
)
async def test_unique_violation_fails(
    ledger: SqlLedger, table: str, overrides: dict[str, Any], name: str
) -> None:
    async with ledger.engine.begin() as conn:
        await seed_all(conn)
    with pytest.raises((IntegrityError, LedgerConflict)):
        async with ledger.engine.begin() as conn:
            await conn.execute(
                s.metadata.tables[table].insert().values(**{**ROWS[table], **overrides})
            )


async def test_session_maps_integrity_error_to_ledger_conflict(ledger: SqlLedger) -> None:
    async with ledger.engine.begin() as conn:
        await seed_all(conn)
    with pytest.raises(LedgerConflict):
        async with ledger.transaction() as session:
            await session.connection.execute(
                s.trigger_events.insert().values(**{**ROWS["trigger_events"], "id": 2})
            )
