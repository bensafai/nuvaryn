# Deployment

Processes, databases, configuration and a complete single-VPS setup.

## Backend and infrastructure

### Processes

Nuvaryn has four runtime roles. In development they run together in one process. In production
you can split them.

| Role | Command | Does |
|---|---|---|
| All in one | `nvrn dev` | API, scheduler and worker in one process, with auto reload |
| API | `nvrn serve` | Webhooks and the control API |
| Worker | `nvrn worker` | Dispatcher, housekeeping, runs and executions |
| Scheduler | `nvrn scheduler` | Turns schedule triggers into events, nothing else |

### Databases

| | SQLite (default) | PostgreSQL (`postgres` extra) |
|---|---|---|
| Setup | Nothing, a local file | A server you run or rent |
| Workers | Exactly one worker process (more slots inside it) | Many worker processes on many hosts |
| Good for | Development, small teams, one VPS | Higher throughput, separate API and worker hosts |
| Guarantees | Identical: one contract suite runs unchanged against both | Identical |

The ledger has these tables: `trigger_events`, `trigger_event_agents`, `work_items`, `runs`,
`run_inputs`, `run_state_history`, `run_transcripts`, `budget_days`, `budget_reservations`,
`call_records`, `spend_entries`, `plans`, `approvals`, `executions`, `execution_attempts`,
`execution_receipts`, `execution_resolutions` and `process_leases`. Schema changes are Alembic migrations tested on both
databases.

### Deployment shapes

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/deployment-dark.svg">
  <img src="assets/diagrams/deployment-light.svg" alt="Two ways to run it: Start with one server and a file. Move to PostgreSQL when one worker is not enough.">
</picture>

### Configuration

Settings come from, lowest to highest precedence: defaults, `nuvaryn.toml`, the active
`[profile.<name>]` table, `.env` (dev profile only), then `NUVARYN_*` environment variables.
Secrets (API keys, webhook secrets, tokens, database password) are refused in `nuvaryn.toml` and
must come from the environment. The full list is in the
[settings reference](reference/settings.md).

A typical production setting file:

```toml
[database]
url = "postgresql+asyncpg://nuvaryn@db.internal:5432/nuvaryn"

[budget]
daily_cap_usd = "20.00"
timezone = "Europe/Berlin"

[models.roles.default]
chain = [
  { provider = "openai", model = "gpt-5-mini" },
  { provider = "anthropic", model = "claude-haiku-5-5" },
]

[api]
host = "127.0.0.1"
port = 8000

[logging]
format = "json"
```

Model names here are examples. Nuvaryn never hard-codes one.

### Security model in short

- Webhooks are verified with HMAC before anything is stored. Two secrets can overlap for rotation.
- Event payloads reach the model wrapped in a randomly delimited untrusted block.
- The agent gets read-scoped clients only. Write tokens are reachable only from executors.
- The control API uses bearer tokens with `read` or `approve` scope.
- Secrets are `SecretStr` everywhere and are tested not to leak into rows, logs, traces, CLI
  output or API responses (canary tests).

The [threat model](threat-model.md) lists what is covered and what is not.

## Running on a VPS

This section describes a small, sturdy setup: one Linux VPS, PostgreSQL on the same machine, a
reverse proxy for TLS, and the three roles as systemd services. Nuvaryn does not ship these unit
files or proxy configs. Treat them as a starting point you adapt.

### 1. Prepare the machine

```text
sudo apt install postgresql caddy        # or nginx, any TLS reverse proxy works
curl -LsSf https://astral.sh/uv/install.sh | sh
sudo useradd --system --create-home --home-dir /srv/agents agents
```

Create a database and a user:

```text
sudo -u postgres createuser --pwprompt nuvaryn
sudo -u postgres createdb --owner nuvaryn nuvaryn
```

### 2. Deploy the project

Copy your project (the directory `nvrn init` created) to `/srv/agents/app`, then as the `agents`
user (add the provider extras you use to the `nuvaryn[postgres]` line):

```text
cd /srv/agents/app
uv add "nuvaryn[postgres]"
uv sync --frozen
```

### 3. Provide secrets through the environment

Create `/etc/agents/nuvaryn.env`, readable only by root and the service user:

```text
NUVARYN_PROFILE=prod
NUVARYN_DATABASE__URL=postgresql+asyncpg://nuvaryn@127.0.0.1:5432/nuvaryn
NUVARYN_DATABASE__PASSWORD=<database password>
NUVARYN_PROVIDERS__OPENAI__API_KEY=<provider key>
NUVARYN_INGESTION__SOURCES__GITHUB={"github.com": {"secrets": ["<webhook secret>"]}}
NUVARYN_INGESTION__BOT_IDENTITIES={"github:github.com": ["<your-bot-login>"]}
NUVARYN_API__TOKENS__OPS__SCOPE=approve
NUVARYN_API__TOKENS__OPS__VALUES=["<long random token>"]
```

`.env` files are read in the dev profile only. In production, use real environment variables.

### 4. Migrate and check

```text
set -a; . /etc/agents/nuvaryn.env; set +a
uv run nvrn migrate
uv run nvrn doctor
```

### 5. Run the roles as services

One unit per role. Here is the worker, the others differ only in the command (`serve`,
`scheduler`):

```text
# /etc/systemd/system/nuvaryn-worker.service
[Unit]
Description=Nuvaryn worker
After=network-online.target postgresql.service

[Service]
User=agents
WorkingDirectory=/srv/agents/app
EnvironmentFile=/etc/agents/nuvaryn.env
ExecStart=/home/agents/.local/bin/uv run --frozen nvrn worker
KillSignal=SIGTERM
TimeoutStopSec=45
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

`TimeoutStopSec` should be longer than `worker.shutdown_grace_s` (30 s by default), so a run in
flight can finish or hand back its lease cleanly.

```text
sudo systemctl daemon-reload
sudo systemctl enable --now nuvaryn-serve nuvaryn-worker nuvaryn-scheduler
```

### 6. Put TLS in front of the API

The API listens on `127.0.0.1:8000` by default. Expose it through the proxy only:

```text
# /etc/caddy/Caddyfile
agents.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

Point the GitHub webhook at `https://agents.example.com/webhooks/github/github.com`. Health checks
are at `/healthz` and `/readyz`.

### SQLite on a VPS

SQLite works well on a single VPS, with two rules: the database file must be on a local disk
(`nvrn doctor` fails on a network filesystem), and there is exactly one `nvrn worker`. A second one
refuses to start and tells you to move to PostgreSQL. `serve` and `scheduler` may still run as
separate processes.

### Backups and housekeeping

- Back up the ledger like any database (`pg_dump`, or copy the SQLite file with the
  `sqlite3 .backup` command while it runs).
- Transcripts and plan contents are pruned after `retention.days` (30 by default) by the worker's
  housekeeping. Metadata (who approved what, when, at what cost, and every operator decision on an
  execution) stays. The plan of an approval that can still be decided is never pruned.
- `nvrn executions list --state reconciliation_required` shows actions that wait for a person. Check
  it regularly or alert on the hook.
- Hooks are delivered at most once: a crash or shutdown between the ledger write and the hook loses the
  call. Use
  them for notifications, and read the ledger or the API for anything that must be complete.
- `approvals.expiry_h` may be 1 to 8760, `executor.max_attempts` 1 to 100, and `executor.backoff_base_s`
  and `executor.backoff_cap_s` up to 86400.
