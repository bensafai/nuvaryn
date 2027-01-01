"""Ledger tables of increments 1.1 and 1.3 in SQLAlchemy Core.

Timestamps are BIGINT UTC microseconds, money is BIGINT nano-USD. Check
constraints carry short names that the naming convention expands to `ck_<table>_<name>`. Checks
do not overlap: one bad value violates exactly one check, so the reported name is unambiguous
(the order of checks is not preserved by autogenerate).
"""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Dialect,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    Table,
    TypeDecorator,
    UniqueConstraint,
    text,
)
from sqlalchemy import Text as SqlText

from nuvaryn.types import storable_text

metadata = MetaData(
    naming_convention={
        "pk": "pk_%(table_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    }
)


class Text(TypeDecorator[str]):
    """TEXT that every database accepts. Model output, webhook fields and provider errors reach
    these columns, and one refused character would fail the write of an outcome."""

    impl = SqlText
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Dialect) -> str | None:
        return None if value is None else storable_text(value)


# SQLite needs INTEGER PRIMARY KEY for rowid autoincrement.
Id = BigInteger().with_variant(Integer(), "sqlite")


def _pk() -> Column[int]:
    return Column("id", Id, primary_key=True, autoincrement=True)


def _in(col: str, *values: str) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


def _fk(name: str, target: str, *, nullable: bool = False) -> Column[int]:
    return Column(name, Id, ForeignKey(target), nullable=nullable)


EVENT_OUTCOMES = (
    "dispatched",
    "coalesced",
    "skipped_guard",
    "capped",
    "dropped_self_authored",
    "dropped_unbound",
)
RUN_ACTIVE = "state IN ('queued', 'budget_blocked', 'running')"

trigger_events = Table(
    "trigger_events",
    metadata,
    _pk(),
    Column("source", Text, nullable=False),
    Column("source_instance", Text, nullable=False),
    Column("delivery_id", Text, nullable=False),
    Column("event_type", Text, nullable=False),
    Column("actor", Text),
    Column("event_time", BigInteger, nullable=False),
    Column("received_at", BigInteger, nullable=False),
    Column("target_agent", Text),
    Column("payload", JSON),
    Column("content_pruned_at", BigInteger),
    Column("state", Text, nullable=False),
    Column("outcome_reason", Text),
    Column("outcome_at", BigInteger),
    Column("trace_id", Text, nullable=False),
    CheckConstraint(_in("source", "github", "schedule", "manual"), name="source"),
    CheckConstraint(_in("state", "received", *EVENT_OUTCOMES), name="state"),
    CheckConstraint(
        f"NOT {_in('state', *EVENT_OUTCOMES)} "
        "OR (outcome_reason IS NOT NULL AND outcome_at IS NOT NULL)",
        name="outcome",
    ),
    UniqueConstraint("source", "delivery_id"),
    Index(
        "ix_trigger_events_received",
        "id",
        sqlite_where=text("state = 'received'"),
        postgresql_where=text("state = 'received'"),
    ),
    Index(
        "ix_trigger_events_pruning",
        "outcome_at",
        sqlite_where=text("payload IS NOT NULL"),
        postgresql_where=text("payload IS NOT NULL"),
    ),
)

work_items = Table(
    "work_items",
    metadata,
    _pk(),
    Column("agent_name", Text, nullable=False),
    Column("work_key", Text, nullable=False),
    Column("pending_version", Integer, nullable=False, server_default=text("0")),
    Column("processed_version", Integer, nullable=False, server_default=text("0")),
    Column("last_run_started_at", BigInteger),
    Column("runs_day", Text),
    Column("runs_today", Integer, nullable=False, server_default=text("0")),
    Column("created_at", BigInteger, nullable=False),
    UniqueConstraint("agent_name", "work_key"),
    CheckConstraint("processed_version <= pending_version", name="versions"),
)

runs = Table(
    "runs",
    metadata,
    _pk(),
    _fk("work_item_id", "work_items.id"),
    Column("agent_name", Text, nullable=False),
    Column("state", Text, nullable=False),
    Column("failure_reason", Text),
    Column("contract_hash", Text, nullable=False),
    Column("contract_version", Text, nullable=False),
    Column("worst_case_nanos", BigInteger, nullable=False),
    Column("max_attempts", Integer, nullable=False),
    Column("attempt_count", Integer, nullable=False, server_default=text("0")),
    Column("fencing_token", Integer, nullable=False, server_default=text("0")),
    Column("lease_owner", Text),
    Column("lease_expires_at", BigInteger),
    Column("not_before", BigInteger, nullable=False),
    Column("blocked_day", Text),
    Column("input_version", Integer),
    Column("trace_id", Text, nullable=False),
    Column("created_at", BigInteger, nullable=False),
    Column("started_at", BigInteger),
    Column("ended_at", BigInteger),
    CheckConstraint(
        _in(
            "state",
            "queued",
            "budget_blocked",
            "running",
            "proposed",
            "completed_noop",
            "failed",
            "failed_limit",
        ),
        name="state",
    ),
    CheckConstraint(
        "state NOT IN ('failed', 'failed_limit') OR failure_reason IS NOT NULL",
        name="failure_reason",
    ),
    CheckConstraint("attempt_count <= max_attempts", name="attempts"),
    Index(
        "uq_runs_active_work_item",
        "work_item_id",
        unique=True,
        sqlite_where=text(RUN_ACTIVE),
        postgresql_where=text(RUN_ACTIVE),
    ),
    Index(
        "ix_runs_claimable",
        "state",
        "not_before",
        "id",
        sqlite_where=text(RUN_ACTIVE),
        postgresql_where=text(RUN_ACTIVE),
    ),
)

trigger_event_agents = Table(
    "trigger_event_agents",
    metadata,
    _fk("event_id", "trigger_events.id"),
    Column("agent_name", Text, nullable=False),
    Column("work_key", Text, nullable=False),
    _fk("work_item_id", "work_items.id", nullable=True),
    Column("item_version", Integer),
    Column("outcome", Text, nullable=False),
    Column("reason", Text, nullable=False),
    _fk("run_id", "runs.id", nullable=True),
    PrimaryKeyConstraint("event_id", "agent_name"),
    CheckConstraint(
        _in("outcome", "dispatched", "coalesced", "skipped_guard", "capped"), name="outcome"
    ),
)

run_inputs = Table(
    "run_inputs",
    metadata,
    _fk("run_id", "runs.id"),
    _fk("event_id", "trigger_events.id"),
    PrimaryKeyConstraint("run_id", "event_id"),
)

run_state_history = Table(
    "run_state_history",
    metadata,
    _pk(),
    _fk("run_id", "runs.id"),
    Column("from_state", Text),
    Column("to_state", Text, nullable=False),
    Column("reason", Text),
    Column("attempt_no", Integer),
    Column("fencing_token", Integer),
    Column("actor", Text, nullable=False),
    Column("at", BigInteger, nullable=False),
)

run_transcripts = Table(
    "run_transcripts",
    metadata,
    _fk("run_id", "runs.id"),
    Column("attempt_no", Integer, nullable=False),
    Column("messages", JSON),
    Column("content_pruned_at", BigInteger),
    PrimaryKeyConstraint("run_id", "attempt_no"),
)

budget_days = Table(
    "budget_days",
    metadata,
    Column("day", Text, primary_key=True),
    Column("spent_nanos", BigInteger, nullable=False, server_default=text("0")),
    Column("reserved_nanos", BigInteger, nullable=False, server_default=text("0")),
    CheckConstraint("spent_nanos >= 0 AND reserved_nanos >= 0", name="non_negative"),
)

budget_reservations = Table(
    "budget_reservations",
    metadata,
    _pk(),
    _fk("run_id", "runs.id"),
    Column("attempt_no", Integer, nullable=False),
    Column("day", Text, ForeignKey("budget_days.day"), nullable=False),
    Column("reserved_nanos", BigInteger, nullable=False),
    Column("state", Text, nullable=False),
    Column("settled_nanos", BigInteger),
    Column("settled_at", BigInteger),
    UniqueConstraint("run_id", "attempt_no"),
    CheckConstraint(_in("state", "held", "settled"), name="state"),
)

call_records = Table(
    "call_records",
    metadata,
    _pk(),
    _fk("run_id", "runs.id"),
    Column("attempt_no", Integer, nullable=False),
    _fk("reservation_id", "budget_reservations.id"),
    Column("fencing_token", Integer, nullable=False),
    Column("kind", Text, nullable=False),
    Column("role", Text, nullable=False),
    Column("chain_index", Integer, nullable=False),
    Column("provider", Text, nullable=False),
    Column("model", Text, nullable=False),
    Column("answered_provider", Text),
    Column("answered_model", Text),
    Column("state", Text, nullable=False),
    Column("output_ceiling_tokens", Integer, nullable=False),
    Column("input_tokens_bound", Integer, nullable=False),
    Column("input_bound_method", Text, nullable=False),
    Column("worst_case_nanos", BigInteger, nullable=False),
    Column("input_tokens", Integer),
    Column("output_tokens", Integer),
    Column("actual_nanos", BigInteger),
    Column("ceiling_breached", Boolean, nullable=False, server_default=text("false")),
    Column("price_snapshot_version", Text, nullable=False),
    Column("price_estimated", Boolean, nullable=False),
    Column("error", Text),
    Column("opened_at", BigInteger, nullable=False),
    Column("closed_at", BigInteger),
    CheckConstraint(_in("kind", "inference", "embedding"), name="kind"),
    CheckConstraint(_in("state", "open", "closed"), name="state"),
    CheckConstraint(
        "state <> 'closed' OR actual_nanos IS NOT NULL OR error IS NOT NULL", name="actual"
    ),
    CheckConstraint(
        _in("input_bound_method", "provider_count", "utf8_bytes"), name="input_bound_method"
    ),
    Index("ix_call_records_run_attempt_state", "run_id", "attempt_no", "state"),
)

spend_entries = Table(
    "spend_entries",
    metadata,
    _pk(),
    Column("day", Text, ForeignKey("budget_days.day"), nullable=False),
    _fk("run_id", "runs.id"),
    _fk("call_record_id", "call_records.id"),
    Column("basis", Text, nullable=False),
    Column("provider", Text, nullable=False),
    Column("model", Text, nullable=False),
    Column("role", Text, nullable=False),
    Column("usd_nanos", BigInteger, nullable=False),
    Column("price_snapshot_version", Text, nullable=False),
    Column("estimated", Boolean, nullable=False),
    Column("at", BigInteger, nullable=False),
    UniqueConstraint("call_record_id"),
    CheckConstraint(_in("basis", "actual", "open_worst_case"), name="basis"),
)

plans = Table(
    "plans",
    metadata,
    _pk(),
    _fk("run_id", "runs.id"),
    Column("schema_version", Text, nullable=False),
    Column("plan_hash", Text, nullable=False),
    Column("action_count", Integer, nullable=False),
    Column("conclusion", Text),
    Column("content", JSON),
    Column("content_pruned_at", BigInteger),
    Column("created_at", BigInteger, nullable=False),
    UniqueConstraint("run_id"),
)

EXPIRED_REASONS = ("timeout", "superseded")

approvals = Table(
    "approvals",
    metadata,
    _pk(),
    _fk("plan_id", "plans.id"),
    _fk("work_item_id", "work_items.id"),
    Column("state", Text, nullable=False),
    Column("expired_reason", Text),
    Column("expires_at", BigInteger, nullable=False),
    Column("decider", Text),
    Column("decided_plan_hash", Text),
    Column("decision_reason", Text),
    Column("decided_at", BigInteger),
    Column("created_at", BigInteger, nullable=False),
    UniqueConstraint("plan_id"),
    CheckConstraint(_in("state", "pending", "approved", "rejected", "expired"), name="state"),
    CheckConstraint(
        "expired_reason IS NULL OR " + _in("expired_reason", *EXPIRED_REASONS),
        name="expired_reason",
    ),
    CheckConstraint(
        "(state = 'expired') = COALESCE(" + _in("expired_reason", *EXPIRED_REASONS) + ", false)",
        name="expired_reason_iff",
    ),
    CheckConstraint(
        "state NOT IN ('approved', 'rejected') "
        "OR (decided_plan_hash IS NOT NULL AND decided_at IS NOT NULL)",
        name="decided",
    ),
    Index(
        "ix_approvals_pending_work_item",
        "work_item_id",
        sqlite_where=text("state = 'pending'"),
        postgresql_where=text("state = 'pending'"),
    ),
    Index(
        "ix_approvals_pending_expiry",
        "expires_at",
        sqlite_where=text("state = 'pending'"),
        postgresql_where=text("state = 'pending'"),
    ),
    Index(
        "ix_approvals_approved_work_item",
        "work_item_id",
        sqlite_where=text("state = 'approved'"),
        postgresql_where=text("state = 'approved'"),
    ),
)

EXECUTION_RETRY = "state IN ('pending', 'in_progress')"

executions = Table(
    "executions",
    metadata,
    _pk(),
    _fk("approval_id", "approvals.id"),
    _fk("plan_id", "plans.id"),
    Column("action_index", Integer, nullable=False),
    Column("action_type", Text, nullable=False),
    Column("effect_class", Text, nullable=False),
    Column("idempotency_key", Text, nullable=False),
    Column("state", Text, nullable=False),
    Column("attempt_count", Integer, nullable=False, server_default=text("0")),
    Column("max_attempts", Integer, nullable=False),
    Column("next_retry_at", BigInteger, nullable=False),
    Column("fencing_token", Integer, nullable=False, server_default=text("0")),
    Column("lease_owner", Text),
    Column("lease_expires_at", BigInteger),
    Column("outcome_reason", Text),
    Column("external_ref", Text),
    Column("resolution", Text),
    Column("resolved_by", Text),
    Column("resolved_at", BigInteger),
    Column("updated_at", BigInteger, nullable=False),
    UniqueConstraint("idempotency_key"),
    UniqueConstraint("plan_id", "action_index"),
    CheckConstraint(
        _in("effect_class", "idempotent", "reconcilable", "unsafe"), name="effect_class"
    ),
    CheckConstraint(
        _in(
            "state",
            "pending",
            "in_progress",
            "succeeded",
            "failed",
            "reconciliation_required",
            "skipped_precondition",
        ),
        name="state",
    ),
    CheckConstraint(
        "resolution IS NULL OR " + _in("resolution", "applied", "not_applied"), name="resolution"
    ),
    Index(
        "ix_executions_retry",
        "state",
        "next_retry_at",
        "id",
        sqlite_where=text(EXECUTION_RETRY),
        postgresql_where=text(EXECUTION_RETRY),
    ),
)

execution_attempts = Table(
    "execution_attempts",
    metadata,
    _pk(),
    _fk("execution_id", "executions.id"),
    Column("attempt_no", Integer, nullable=False),
    Column("kind", Text, nullable=False),
    Column("fencing_token", Integer, nullable=False),
    Column("started_at", BigInteger, nullable=False),
    UniqueConstraint("execution_id", "attempt_no"),
    CheckConstraint(_in("kind", "send", "reconcile"), name="kind"),
)

execution_receipts = Table(
    "execution_receipts",
    metadata,
    _pk(),
    _fk("attempt_id", "execution_attempts.id"),
    Column("status", Text, nullable=False),
    Column("external_ref", Text),
    Column("error", Text),
    Column("recorded_at", BigInteger, nullable=False),
    UniqueConstraint("attempt_id"),
    CheckConstraint(
        _in(
            "status",
            "success",
            "retryable_failure",
            "permanent_failure",
            "ambiguous",
            "reconciled_applied",
            "reconciled_not_applied",
            "reconcile_undetermined",
        ),
        name="status",
    ),
)

# Append-only: every operator decision on an execution. It settles the attempts up to `attempt_no`.
execution_resolutions = Table(
    "execution_resolutions",
    metadata,
    _pk(),
    _fk("execution_id", "executions.id"),
    Column("attempt_no", Integer, nullable=False),
    Column("resolution", Text, nullable=False),
    Column("decider", Text, nullable=False),
    Column("reason", Text),
    Column("resolved_at", BigInteger, nullable=False),
    CheckConstraint(_in("resolution", "applied", "not_applied", "abandoned"), name="resolution"),
    Index(None, "execution_id"),
)

# 1.3: leased singleton rows (worker_singleton, housekeeping jobs). Correctness never depends on
# them.
process_leases = Table(
    "process_leases",
    metadata,
    Column("name", Text, primary_key=True),
    Column("owner", Text),
    Column("fencing_token", Integer, nullable=False, server_default=text("0")),
    Column("expires_at", BigInteger),
)
