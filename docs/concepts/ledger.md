# The ledger

All runtime state lives in one relational database, the **ledger**. There is no in-memory queue,
no Redis and no second workflow engine. If a process dies, everything it was doing is still in the
ledger, and the next worker picks it up from there.

The ledger is either an embedded SQLite file (the default) or PostgreSQL. The guarantees are the
same on both, and one contract test suite runs against each. See [Databases](../databases.md).

## What is in it

| Area | Tables |
|---|---|
| Ingestion | `trigger_events`, `trigger_event_agents`, `work_items` |
| Orchestration | `runs`, `run_inputs`, `run_state_history`, `run_transcripts`, `process_leases` |
| Governance | `plans`, `approvals`, `executions`, `execution_attempts`, `execution_receipts`, `execution_resolutions` |
| Cost | `budget_days`, `budget_reservations`, `call_records`, `spend_entries` |

The key columns and relations are in [the ledger schema](../diagrams/architecture.md#the-ledger-schema).

Every schema change is an Alembic migration that runs on both databases. `nvrn migrate` applies the
framework's migrations first, then your project's own, from `migrations/`.

## Leases: who is working on what

A worker does not lock a run in memory. It **claims** it in the ledger: one conditional `UPDATE`
that sets the state to `running`, writes a lease expiry a couple of minutes ahead, and increments
the run's **fencing token**. While the worker is busy it extends the lease with a heartbeat.

If the worker crashes, the lease simply runs out. Another worker sees the expired lease, claims the
run again (the token goes up once more), and starts a new attempt. After `max_attempts` (default 3)
the run fails with `attempts_exhausted` instead of looping forever.

## Fencing tokens: what happens to the worker that was only asleep

A crashed worker is easy. The hard case is a worker that only *paused*: a long garbage-collection
stop, a laptop lid closed, a VM migrated. When it wakes up it still believes it owns the run.

That is what the fencing token is for. Every write a worker makes about a run or an execution
carries `AND fencing_token = :my_token`. After a reclaim the token in the ledger is higher, so the
sleeper's write affects zero rows. The worker notices and stops. It cannot overwrite the newer
attempt's result.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/lease-fencing-dark.svg">
  <img src="../assets/diagrams/lease-fencing-light.svg" alt="Two workers, one run: A worker that wakes up too late cannot overwrite the work of its successor.">
</picture>

Executors are fenced the same way, and they check the token once more in the transaction that
records the send attempt, right before the request goes out. The one gap that remains is described
in [Known limits](../limits.md#residual-pre-send-window).

## Inspecting it

You rarely need SQL. `nvrn runs list`, `nvrn runs show <id>` and `nvrn approvals show <id>` print
what the ledger knows: inputs, transcript, plan, cost, call records, attempts and receipts.

## Retention

Payloads, prompts, model responses and plan content are cleared after `retention.days` (default 30),
counted from the end of processing. Identifiers, states, timestamps, costs and receipts stay, so the
history remains auditable. Anything still in flight, such as an approval
that can still be decided, is never pruned.
`nvrn ledger:prune` applies the same rule on demand.
