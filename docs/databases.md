# Databases

Nuvaryn keeps all runtime state in one ledger database. Two are supported: embedded SQLite (the
default) and PostgreSQL (the `postgres` extra). The correctness guarantees are the same on both and
are proven by one ledger contract suite that runs unchanged against each. Concurrency and
throughput differ.

## Guarantees on both databases

- Approvals are decided by compare-and-set: of two conflicting decisions exactly one wins.
- Budget reservations are conditional updates of one row per budget day: spent plus reserved
  never exceeds the daily cap.
- Runs and executions are claimed with an expiring lease and a fencing token. A write by a holder
  whose token is stale affects zero rows and the holder stops.
- A trigger event is stored once per `(source, delivery_id)`. Redeliveries and a second scheduler
  instance hit the unique constraint.
- Every schema change is an Alembic migration that runs on both databases.

## SQLite (embedded)

| Aspect | Behaviour |
|---|---|
| URL | `sqlite+aiosqlite:///./var/ledger.db` (default) |
| Writers | One write transaction at a time, `BEGIN IMMEDIATE`, WAL mode, `busy_timeout` 30 s |
| Worker processes | Exactly one per ledger. A second `nvrn worker` refuses to start and names PostgreSQL |
| Concurrent runs | Any number of slots inside that one worker |
| API and scheduler | May run as separate processes next to the worker |
| Filesystem | Local only. `nvrn doctor` fails on a network filesystem |
| Measured | 100 signed webhooks arriving at once are all acknowledged well under 10 s on loopback |

Throughput is bounded by the single writer: every claim, dispatch and decision waits for the
previous write transaction to commit.

## PostgreSQL (server)

| Aspect | Behaviour |
|---|---|
| URL | `postgresql+asyncpg://user@host:5432/db`, the password in the secret `database.password` (`NUVARYN_DATABASE__PASSWORD` or a secret file), never in the URL |
| Writers | Row-level locks, READ COMMITTED |
| Worker processes | Any number. Event batches, runs and executions are claimed with `FOR UPDATE SKIP LOCKED`, so a worker never waits on a row another worker holds |
| Serialization point | Claims that reserve budget update the same `budget_days` row and therefore commit one after another |
| Lost workers | A run or execution whose lease expires becomes claimable by another worker |

Install with `uv add 'nuvaryn[postgres]'`, then run `nvrn migrate` against the server before the
first start. Every runtime process refuses to start while framework migrations are pending.

## Clocks

Every timestamp is taken from the clock of the process that writes it, not from the database
server. Leases, cooldowns, approval expiry, schedules and the budget day are compared against
those timestamps, so every host that shares one ledger must keep its clock synchronized (NTP,
chrony or the cloud provider's time service).

Skew does not break correctness. A write by a holder whose fencing token is stale affects zero rows
however far the clocks disagree, and approvals are decided by compare-and-set. Skew only moves
timing by its size: a host whose clock runs ahead sees a lease expire early and takes the run over
(the previous holder's next write is refused), a host that runs behind waits longer before
reclaiming, and cooldowns, expiry and the budget day boundary shift by the same amount. The
pre-send lease check before an external call measures on the local monotonic clock and is not
affected. Keep skew well below `worker.heartbeat_s` (default 20 s) so a lease is never reclaimed
from a live worker.

## Choosing

Start on SQLite. Move to PostgreSQL when one worker process is not enough, or when several hosts
must share one ledger.
