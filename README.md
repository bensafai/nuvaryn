# Nuvaryn

Nuvaryn is a runtime for AI agents that act on their own, without letting them act behind your
back.

An agent built with Nuvaryn wakes up when something happens: a webhook arrives, a schedule fires,
or someone hands it work. It reads what it needs, thinks, and writes down a plan. Then it stops. A
person looks at the plan and approves it, and only then does a small, boring piece of code (an
executor) change anything in the outside world. Every step is recorded in one database, the
ledger, so a crash never loses work and never repeats a side effect it should not repeat.

Nuvaryn sits on top of [pydantic-ai](https://ai.pydantic.dev/). Your agents stay plain
pydantic-ai `Agent` objects. Nuvaryn adds what you need once an agent runs unattended: triggers,
a durable ledger, budgets, approvals, safe execution and an audit trail.

> **Status:** Phase 1 (the runtime foundation) is feature complete and tested, but not yet
> released on PyPI. The package version is `0.1.0.dev0`. See [Project status](#project-status).

## Contents

- [Why Nuvaryn exists](#why-nuvaryn-exists)
- [What it does](#what-it-does)
- [A first look](#a-first-look)
- [User stories](#user-stories)
- [User journey](#user-journey)
- [System design](#system-design)
- [Solution architecture](#solution-architecture)
- [Backend and infrastructure](#backend-and-infrastructure)
- [Installing locally](#installing-locally)
- [Running on a VPS](#running-on-a-vps)
- [Testing](#testing)
- [How Nuvaryn compares](#how-nuvaryn-compares)
- [Project status](#project-status)
- [FAQ](#faq)
- [Further reading](#further-reading)
- [Contributing and license](#contributing-and-license)

## Why Nuvaryn exists

Chat agents are easy to trust because a human is in the loop at every turn. Proactive agents are
different. They run at 3 a.m., they react to events nobody is watching, and they talk to systems
that matter: your issue tracker, your CRM, your billing. Three things tend to go wrong:

1. **They do things twice.** A worker crashes after sending an email but before recording that it
   did. On restart the email goes out again.
2. **They spend money nobody approved.** A loop of tool calls, a retry storm or a prompt injection
   burns through tokens overnight.
3. **They act on bad reasoning.** A model misreads an issue and closes it, or a crafted webhook
   payload talks the agent into posting something it should not.

Nuvaryn's answer is a strict separation that runs through the whole design:

- The **agent** only reads and proposes. Its tools are read-only. Its output is a typed `Plan`.
- A **human** approves the exact plan, identified by a hash.
- An **executor** carries out approved actions, with idempotency keys, attempt records and
  receipts, so it knows whether something already happened.
- The **ledger** is the single source of truth for all of it, on SQLite or PostgreSQL.

## What it does

| Capability | What you get |
|---|---|
| Triggers | Signed webhooks, schedules and manual dispatch. Guards filter events before any model is called. |
| Work items | Many events about one thing (say, one GitHub issue) become one run, with coalescing, cooldowns and a daily cap per item. |
| Self-trigger protection | Events authored by your own bot are dropped, so the agent never reacts to its own writes. |
| Agent contract | Each agent declares its triggers, limits, actions and executors in a validated `AgentContract`. Mistakes are reported all at once with `NVR-A0xx` codes. |
| Metered models | Every request carries an output ceiling. A write-ahead call record exists before the request is sent. Unpriced models are refused. |
| Budgets | A hard daily cap in USD. Each run reserves its worst case before it starts, so concurrent runs cannot overshoot. |
| Model roles | Agents ask for a role (`default`, `triage`), settings map roles to provider chains with fallback. No model name lives in code. |
| Approvals | Plans wait for a decision through the CLI or the HTTP control API. Decisions are bound to the plan hash, expire, and are superseded by newer plans. |
| Safe execution | Executors declare an effect class (`idempotent`, `reconcilable`, `unsafe`). Ambiguous outcomes are reconciled or escalated, never blindly retried. |
| Durability | Leases with fencing tokens on runs and executions. A worker that lost its lease cannot write. |
| Observability | Structured logs, lifecycle hooks, OpenTelemetry run spans, and `nvrn runs show` for the full story of a run. |
| Offline testing | A pytest plugin with fake models, a controllable clock, signed webhook helpers and assertions. CI never calls a model provider. |

## A first look

This is the complete hello-world agent that `nvrn init` generates. It is a normal pydantic-ai
agent, a plan type, an executor, and a contract that tells Nuvaryn how to run them.

```python
# app/agents/hello.py
"""Hello world: plans one note per dispatch. The note is written only after approval."""
from typing import Literal

from pydantic import BaseModel
from pydantic_ai import Agent
from nuvaryn import AgentContract, Plan
from nuvaryn.governance.ports import PreconditionResult, Success

class Note(BaseModel):
    text: str

class NoteAction(BaseModel):
    type: Literal["note"]
    params: Note

class HelloPlan(Plan):
    actions: list[NoteAction]

agent = Agent(output_type=HelloPlan, instructions="Propose one friendly note.")

class NoteExecutor:  # the only place with side effects, run after approval
    async def check_preconditions(self, params: object, ctx: object) -> PreconditionResult:
        return PreconditionResult(ok=True)

    async def send(self, params: dict[str, object], ctx: object) -> Success:
        print(Note.model_validate(params).text)  # params arrive as plain JSON
        return Success(external_ref=None)

P = "app.agents.hello"
contract = AgentContract.model_validate({
    "schema_version": 1, "name": "hello", "version": "1", "agent": f"{P}:agent",
    "plan_schema": f"{P}:HelloPlan", "deps_factory": f"{P}:make_deps", "model_role": "default",
    "triggers": [{"kind": "manual"}], "work_key": "hello:{source_instance}", "reads": [],
    "limits": {"max_requests": 3, "max_tool_calls": 1, "max_input_tokens": 8000,
               "max_output_tokens": 1000, "max_output_tokens_per_request": 500,
               "max_wall_time_s": 60, "worst_case_usd": "0.10"}, "approval": "required",
    "actions": [{"type": "note", "params_schema": f"{P}:Note", "effect_class": "idempotent",
                 "executor": f"{P}:NoteExecutor"}]})
def make_deps(read_clients: object, settings: object) -> None:  # no read clients needed
    return None
```

Three things carry the whole design:

- The agent's output is a `HelloPlan`, a list of typed actions. The model cannot write anything.
- `NoteExecutor` is the only code with a side effect, and it runs only after someone approved the
  exact plan.
- The contract caps the run: three requests, 1,000 output tokens, at most ten cents of worst-case
  spend.

Walking it through by hand looks like this:

```bash
nvrn init hello --no-input
```

```text
cd hello
export NUVARYN_PROFILE=test          # offline: no API key, stand-in model
uv run nvrn migrate
uv run nvrn dev                       # terminal 1: API, scheduler and worker in one process

uv run nvrn dispatch hello            # terminal 2
uv run nvrn approvals list
uv run nvrn approvals show <approval-id>
uv run nvrn approvals approve <approval-id> --plan-hash <hash>
uv run nvrn runs show <run-id>        # execution: succeeded
```

The [Quickstart](docs/quickstart.md) explains every step.

## User stories

These are the stories Phase 1 was built and tested against.

- **As a developer**, I want to start a project with one command and see an agent run end to end
  offline, so I can learn the model before I pay for a single token.
- **As a developer**, I want to turn a webhook or a schedule into agent work without writing
  queueing code, so the agent reacts to the world on its own.
- **As a developer**, I want my agent to stay a plain pydantic-ai agent, so I keep its ecosystem
  and can leave Nuvaryn without a rewrite.
- **As an operator**, I want a hard daily spending cap that holds under concurrency and crashes,
  so a bad night costs at most what I agreed to.
- **As a reviewer**, I want to approve or reject the exact plan an agent proposed, and be sure
  nothing happens before I do, so I stay accountable for every effect.
- **As an operator**, I want a crash at any point to neither lose work nor repeat an external
  write, so I can restart processes without fear.
- **As an operator**, I want to switch model providers in settings only, with fallback, so an
  outage or a price change is a config change.
- **As a security-minded team**, I want webhook payloads treated as untrusted data, write tokens
  kept away from the model, and secrets kept out of logs, so prompt injection has nothing to grab.
- **As a team lead**, I want a reference application (GitHub issue triage) that shows all of this
  in one realistic example, so new people can copy a working pattern.

## User journey

The journey of a developer from zero to an agent in production, as Nuvaryn intends it:

```mermaid
journey
    title From first command to production
    section Discover
      Generate a project with nvrn init: 5: Developer
      Run the generated offline test: 5: Developer
      Walk one plan through by hand: 4: Developer
    section Build
      Scaffold an agent with nvrn make:agent: 4: Developer
      Write the plan type and the executor: 3: Developer
      Test offline with fake models and the clock: 4: Developer
    section Connect
      Bind a webhook or schedule trigger: 4: Developer
      Add a real model role in settings: 4: Developer
      Check settings and contracts with nvrn doctor: 4: Operator
    section Operate
      Review and approve plans: 4: Reviewer
      Watch runs, cost and receipts: 4: Operator
      Prune old content on a schedule: 3: Operator
```

And the journey of a single event through the system, using the GitHub triage example:

1. A user opens an issue. GitHub sends a signed webhook to `POST /webhooks/github/github.com`.
2. Nuvaryn verifies the signature, stores the event once (redeliveries are deduplicated) and
   answers `202` within milliseconds.
3. The dispatcher checks the event: is it from our own bot? Is an agent bound to this event type?
   Does the agent's guard accept it? The event joins the work item `issue:octo/demo#42`.
4. A worker claims a run, reserves the run's worst-case cost against today's budget and calls the
   agent with the event wrapped as untrusted data.
5. The agent reads the issue through a read-only client and proposes a plan: add the label `bug`,
   post a short comment.
6. A maintainer runs `nvrn approvals show 7`, reads the plan and approves it with its hash.
7. The executor adds the label (idempotent) and posts the comment with a hidden idempotency marker
   (reconcilable). If the process dies mid-call, the next attempt looks for the marker before
   posting again.
8. GitHub sends webhooks about the label and the comment. They are authored by the bot, so they are
   dropped and start nothing.

## System design

### Core ideas

**The ledger is the source of truth.** There is no in-memory queue that matters. Events, work
items, runs, budget reservations, call records, plans, approvals, executions, attempts and receipts
are rows. Every process can die at any moment and the next one continues from the rows.

**Leases and fencing tokens.** A worker claims a run or an execution with an expiring lease and
receives a fencing token. Every later write is conditional on that token. If the lease expired and
someone else took over, the old worker's writes affect zero rows and it stops. This is how two
workers never both believe they own the same run.

**Write-ahead records around every external call.** Before a model request, Nuvaryn writes a call
record. Before an executor sends, it writes an attempt record. After the call, it writes a receipt.
After a crash, an attempt without a receipt is exactly the signal for "we do not know if this
happened", and the effect class decides what to do next.

**Effect classes instead of hope.**

| Effect class | Meaning | After an ambiguous outcome |
|---|---|---|
| `idempotent` | Doing it twice equals doing it once (setting a label) | Retry |
| `reconcilable` | The executor can check whether it already happened (comment with a marker) | Reconcile, then retry or finish |
| `unsafe` | Neither of the above (sending an email) | Stop in `reconciliation_required` for a human |

**Plans, not tool calls.** LLM-reachable tools are read-only. Anything that changes the world is a
typed action in a plan, executed later by code you wrote and tested, behind an approval.

**Budgets are reserved, not counted afterwards.** A run reserves its contract's worst case
(`worst_case_usd`) before it starts. Spent plus reserved never exceeds the daily cap, even with ten
workers on PostgreSQL. When the run ends, the reservation settles at the actual cost.

### Run lifecycle

```mermaid
stateDiagram-v2
    [*] --> queued: event dispatched
    queued --> running: claimed, budget reserved
    queued --> budget_blocked: no budget left today
    budget_blocked --> running: next budget day
    running --> proposed: plan with actions
    running --> completed_noop: empty plan
    running --> failed: error or attempts exhausted
    running --> failed_limit: usage limit or metering refused
    running --> queued: lease lost, retried
    proposed --> [*]
    completed_noop --> [*]
    failed --> [*]
    failed_limit --> [*]
```

### Approval and execution lifecycle

```mermaid
stateDiagram-v2
    state Approval {
        [*] --> pending
        pending --> approved: approve with plan hash
        pending --> rejected: reject
        pending --> expired: timeout or superseded
    }
    state Execution {
        [*] --> ex_pending
        ex_pending --> in_progress: claimed with lease
        in_progress --> succeeded: success receipt
        in_progress --> ex_pending: retryable, backoff
        in_progress --> failed: permanent failure
        in_progress --> reconciliation_required: unsafe and ambiguous
        ex_pending --> skipped_precondition: precondition false
    }
    approved --> ex_pending: one execution per action
```

`ex_pending` is the execution state `pending`, renamed in the diagram so it does not clash with
the approval state of the same name.

### The path of one event

```mermaid
sequenceDiagram
    autonumber
    participant GH as GitHub
    participant API as Webhook API
    participant L as Ledger
    participant D as Dispatcher
    participant W as Worker
    participant M as Model (metered)
    participant R as Reviewer
    participant X as Executor

    GH->>API: POST /webhooks/github/github.com (signed)
    API->>API: verify HMAC signature
    API->>L: insert trigger_event (unique per delivery)
    API-->>GH: 202 Accepted
    D->>L: read new events
    D->>D: self-authored? bound? guard?
    D->>L: upsert work_item, create or coalesce run
    W->>L: claim run (lease + fencing token), reserve worst case
    W->>M: request with output ceiling
    Note over W,M: call record written before the request
    M-->>W: plan (typed actions)
    W->>L: save plan, create approval (pending)
    R->>L: approve(plan_hash) via CLI or control API
    X->>L: claim execution, write attempt
    X->>GH: add label / post comment (write token)
    X->>L: write receipt, execution succeeded
```

## Solution architecture

Nuvaryn is one Python package organised as a small set of bounded contexts. Each context has a
pure `domain/` package (only stdlib and pydantic, fully unit tested) and talks to the others
through ports. Adapters implement the ports for SQL, GitHub and the mocks.

```mermaid
flowchart LR
    subgraph Entry["Entry points"]
        CLI["cli<br/>nvrn commands"]
        API["api<br/>webhooks + control API"]
        RT["runtime<br/>dev / serve / worker / scheduler"]
    end

    subgraph Contexts["Bounded contexts"]
        ING["ingestion<br/>verify, normalise, guard,<br/>dispatch, schedule"]
        ORC["orchestration<br/>runs, work items, budget,<br/>retention, worker loop"]
        AG["agents<br/>contract, registry,<br/>runner, untrusted input"]
        RO["routing<br/>roles, fallback, metering,<br/>prices, ceilings"]
        GOV["governance<br/>approvals, plan hash,<br/>executor loop, effect classes"]
    end

    subgraph Adapters
        LED["adapters/ledger<br/>SQLAlchemy, Alembic"]
        GHA["adapters/github<br/>read client, executors"]
        MOCK["adapters/mock<br/>mock executor"]
    end

    PAI["pydantic-ai Agent<br/>(used as is)"]
    DB[("Ledger<br/>SQLite or PostgreSQL")]

    CLI --> ORC & GOV & AG
    API --> ING & GOV
    RT --> ING & ORC & GOV
    ING --> ORC
    ORC --> AG
    AG --> RO
    AG --> PAI
    RO --> PAI
    GOV --> GHA & MOCK
    ORC & GOV & ING --> LED
    LED --> DB
```

| Package | Responsibility |
|---|---|
| `nuvaryn.ingestion` | Signature verification, event normalisation, guards, dispatch rules, schedules |
| `nuvaryn.orchestration` | Run state machine, work items, budget days and reservations, worker and run loop, retention |
| `nuvaryn.agents` | `AgentContract`, contract checks, registry, the runner that calls pydantic-ai, untrusted input wrapping |
| `nuvaryn.routing` | Model roles and fallback chains, the metered model wrapper, prices, output ceilings, worst-case cost |
| `nuvaryn.governance` | Approvals, plan hashing, the executor loop, effect class policy, the executor port |
| `nuvaryn.adapters` | SQL ledger with migrations, GitHub read client and executors, mock executor |
| `nuvaryn.api` | FastAPI app: webhooks and the versioned control API under `/api/v1` |
| `nuvaryn.cli` | The `nvrn` command, project and agent generators |
| `nuvaryn.runtime` | Composition of the roles from settings, signals, clock |
| `nuvaryn.settings` | Typed settings from `nuvaryn.toml`, profiles, `.env` and `NUVARYN_*` variables |
| `nuvaryn.testing` | The pytest plugin, fakes and assertion helpers |

Some rules hold everywhere and are checked by architecture tests:

- `pydantic_ai.Agent` is never subclassed, wrapped or re-exported. Only public upstream APIs.
- `domain/` packages import only the standard library and pydantic.
- Contexts reach each other only through ports.
- Model identifiers live in settings, never in source.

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
`execution_receipts` and `process_leases`. Schema changes are Alembic migrations tested on both
databases.

### Deployment shapes

```mermaid
flowchart TB
    subgraph Small["Single VPS (SQLite)"]
        direction TB
        P1["reverse proxy<br/>TLS"] --> S1["nvrn serve"]
        S1 --- F1[("ledger.db")]
        W1["nvrn worker"] --- F1
        C1["nvrn scheduler"] --- F1
    end

    subgraph Large["Scaled (PostgreSQL)"]
        direction TB
        LB["load balancer<br/>TLS"] --> A1["nvrn serve"] & A2["nvrn serve"]
        A1 & A2 --> PG[("PostgreSQL")]
        WA["nvrn worker"] & WB["nvrn worker"] & WC["nvrn worker"] --> PG
        SC["nvrn scheduler"] --> PG
    end

    Ext["GitHub, schedules,<br/>your systems"] --> P1 & LB
    W1 & WA & WB & WC --> LLM["Model providers"]
```

### Configuration

Settings come from, lowest to highest precedence: defaults, `nuvaryn.toml`, the active
`[profile.<name>]` table, `.env` (dev profile only), then `NUVARYN_*` environment variables.
Secrets (API keys, webhook secrets, tokens, database password) are refused in `nuvaryn.toml` and
must come from the environment. The full list is in the
[settings reference](docs/reference/settings.md).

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

The [threat model](docs/threat-model.md) lists what is covered and what is not.

## Installing locally

You need [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer (uv can install Python for
you). No API key is needed to start.

### From source (today)

Nuvaryn is not on PyPI yet, so clone the repository and work from the checkout:

```text
git clone <repository-url> nuvaryn
cd nuvaryn/code
uv sync --all-extras
uv run nvrn --help
```

Create a project next to the checkout:

```text
cd ../..
uv run --project nuvaryn/code nvrn init hello --no-input
cd hello
```

The generated `pyproject.toml` depends on `nuvaryn[openai]==0.1.0.dev0`. Until that version is
published, point it at your checkout by adding this to the project's `pyproject.toml`:

```toml
[tool.uv.sources]
nuvaryn = { path = "../nuvaryn/code", editable = true }
```

Then:

```text
uv sync
uv run pytest                     # the generated offline end-to-end test
export NUVARYN_PROFILE=test
uv run nvrn agents:check          # hello: ok
```

### From PyPI (after the first release)

```bash
uvx --from nuvaryn nvrn init hello --no-input
```

### Useful commands while developing

```bash
nvrn doctor
nvrn config:show
nvrn make:agent summary
nvrn simulate tests/fixtures/issues_opened.json
nvrn runs list
nvrn ledger:prune
```

`nvrn doctor` checks Python, extras, settings, the database, migrations and contracts and prints
pass, warn or fail for each.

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
user:

```text
cd /srv/agents/app
uv add "nuvaryn[postgres]"               # plus the provider extras you use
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
  housekeeping. Metadata (who approved what, when, at what cost) stays. Plans of pending approvals
  are never pruned.

## Testing

Nuvaryn is built test first, and its CI never sends a request to a model provider.

### In your project

The generated project contains an offline end-to-end test. The `nuvaryn` pytest plugin is
installed with the package and gives you:

| Helper | Use |
|---|---|
| `make_fake_model` | A pydantic-ai `TestModel`/`FunctionModel` behind the real metering path |
| `ControllableClock` | Move time forward (`await clock.advance(3600)`) to test schedules, cooldowns, expiry and budget days |
| `signed_webhook_request` | Build a correctly signed webhook for any registered source |
| `FakeGitHub` | An in-memory GitHub for the triage example |
| `assert_plan_proposed`, `assert_no_side_effects`, `assert_run_budget_blocked` | Assertions on ledger state |

```text
uv run pytest
```

Real model calls in tests need an explicit `--nuvaryn-live` flag, and the generated CI template
never passes it.

### In the framework repository

From the repository root:

```text
uv run ruff check . && uv run ruff format --check .
uv run pyright                                   # strict
uv run coverage run --branch --source=nuvaryn -m pytest
uv run coverage json && uv run python scripts/check_coverage.py
scripts/check_licenses.sh
```

To include PostgreSQL, point the suite at a server:

```text
export NUVARYN_TEST_POSTGRES_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/postgres
uv run pytest
```

What the suite proves, besides unit and contract tests:

| Test | What it proves |
|---|---|
| time to triage | A fresh `nvrn init --example github-triage` passes its suite in under 60 s, offline |
| duplicate effects | 1,000 fault-injected executions: zero duplicate effects for idempotent and reconcilable actions |
| stale holder | A worker with a stale fencing token writes nothing and sends nothing |
| budget overshoot | Spent plus reserved never exceeds the daily cap under concurrency and crashes |
| output ceilings | Every model request carries an output ceiling |
| self trigger | A simulated day with bot-authored webhook echoes starts zero runs |
| provider switch | Switching provider in settings only keeps the offline test green |
| webhook ack | 100 signed webhooks are all acknowledged within 10 s |
| simulated day | 24 simulated hours of schedules run in under a second |
| event dedup | 1,000 redeliveries and two schedulers produce zero duplicate events |
| conflicting decisions | 1,000 conflicting decision pairs: exactly one winner each |
| canaries | Canary secrets never appear in rows, logs, traces, CLI output or API responses |
| doc examples | Every code example in the docs and in this README runs |
| no network | A socket guard fails the suite on any connection to a model provider |

Measured at the end of Phase 1 on macOS with Python 3.15: 775 tests passing with PostgreSQL,
branch coverage 98.8% in domain packages and 92.2% elsewhere.

## How Nuvaryn compares

Nuvaryn is narrow on purpose. It is not a general workflow engine and not a multi-agent framework.
The comparison below is a summary from each project's public documentation as we understand it.
Check their current docs before deciding.

| | Nuvaryn | Plain pydantic-ai | LangGraph | Temporal / DBOS | CrewAI, AutoGen | n8n, Zapier |
|---|---|---|---|---|---|---|
| Main job | Run proactive agents safely | Build agents | Build stateful agent graphs | Durable execution of any code | Coordinate several agents | Visual automation workflows |
| Triggers (webhooks, schedules) | Built in, signed, deduplicated | Bring your own | Through a platform or your own | Your own or the platform's | Bring your own | Built in |
| Durable state | Ledger in SQLite or PostgreSQL | None | Checkpointers | Core feature | Limited | Platform managed |
| Human approval of a plan | Core, bound to a plan hash | Tool approvals are possible | Interrupts | Signals, build it yourself | Varies | Approval steps |
| Exactly-once thinking for side effects | Effect classes, attempts, receipts, reconciliation | No | Not the focus | Activities with retries, idempotency is yours | No | Varies |
| Hard spend cap enforced before requests | Yes, reserved worst case | Usage limits per run | No | No | No | No |
| Extra infrastructure | None (SQLite) or PostgreSQL | None | Optional platform | Temporal server, or PostgreSQL for DBOS | None | The platform |

When to pick something else:

- You want a chat assistant with a human at every turn: plain pydantic-ai is enough.
- You need arbitrary long-running business workflows with many steps and compensation: use a
  durable execution engine such as Temporal or DBOS. Nuvaryn deliberately refuses pydantic-ai's
  durability wrappers inside a contract, because two systems of record for one run would disagree
  after a crash.
- You want several agents debating or handing work to each other: a multi-agent framework fits
  better.
- Your team prefers clicking workflows together: n8n or Zapier.

Pick Nuvaryn when an agent should react to the world unattended, must not do things twice, must
not overspend, and must ask a human before it changes anything that matters.

## Project status

| Area | State |
|---|---|
| Walking skeleton (hello world offline, ledger, approvals, mock executor) | Done |
| Triggers and ingestion (webhooks, schedules, dispatch rules, dedup) | Done |
| Production runtime (PostgreSQL, multi worker, control API, hooks, retention, doctor) | Done |
| Reference application (GitHub triage) and documentation | Done |
| CI matrix on Linux, macOS and Windows × Python 3.12 to 3.14 | Open |
| Usability study with five new developers | Not yet run |
| First PyPI release | Not yet |

Known limits are documented honestly in [docs/limits.md](docs/limits.md), among them:
some pydantic-ai capabilities are refused at registration, provider calls made outside the
metered model are not budgeted, computed cost can
differ from the provider's invoice, and there is a small residual window between the last lease
check and the actual send.

## FAQ

**Do I need an API key to try it?**
No. The test profile runs everything offline with a stand-in model. You need a key only when you
want real answers.

**Is my agent locked into Nuvaryn?**
No. Your agent is a plain `pydantic_ai.Agent`. Nuvaryn never subclasses or wraps it, and the
contract only points at it by dotted path. You can run the same agent without Nuvaryn.

**Can an agent ever change something without approval?**
Not through Nuvaryn. LLM-reachable tools must be read-only, tools that ask for approval are
rejected at registration (`NVR-A004`), and executors only run actions of an approved plan. If you
hand your agent a tool that writes on its own, you have stepped outside that guarantee.

**What happens if the worker crashes in the middle of a run?**
Its lease expires and another claim continues the run. The budget reservation settles at actual
cost plus the worst case of any open call. If the crash hit during an executor call, the attempt
without a receipt tells the next worker to retry, reconcile or escalate, depending on the effect
class.

**What if two people approve and reject at the same time?**
Exactly one decision wins, the other gets a clear refusal (`409` from the API, exit code 6 from the
CLI). This is tested with 1,000 conflicting pairs.

**Can I auto-approve?**
Phase 1 requires a human decision for every plan with actions. A plan without actions ends as
`completed_noop` and needs nothing.

**Why can't I use the DBOS or Temporal capability of pydantic-ai in a contract?**
Because the ledger already is the durable record of the run. A second durability layer would keep
its own state, and after a crash the two could disagree about what happened. Registration rejects
these capabilities with `NVR-A003`.

**Which model providers are supported?**
OpenAI, Anthropic, Google and any OpenAI-compatible endpoint (for example a local server), each
through its pydantic-ai extra. Roles can chain several providers with fallback.

**How accurate is the cost tracking?**
Cost is computed from token usage and a price snapshot, with overrides in settings. It is close
but can differ from your invoice. The daily cap is enforced on the computed value, conservatively,
by reserving each run's worst case up front.

**SQLite or PostgreSQL?**
Start with SQLite. Move to PostgreSQL when you need more than one worker process or separate hosts.
The guarantees are the same, only throughput and topology change.

**How do I stop the agent reacting to its own comments?**
List your bot's login in `ingestion.bot_identities`. Events it authored are dropped before
dispatch. The self-trigger test simulates a full day of such echoes.

**Is Windows supported?**
The code handles Windows signals (`CTRL_BREAK_EVENT`) and paths. The full CI matrix on Windows is
still open, so treat Windows as untested for now.

## Further reading

- [Quickstart](docs/quickstart.md): ten minutes, no API key.
- Concepts: [triggers](docs/concepts/triggers.md),
  [work items](docs/concepts/work-items.md), [the ledger](docs/concepts/ledger.md),
  [the agent contract](docs/concepts/agent-contract.md),
  [approvals](docs/concepts/approvals.md),
  [effect classes](docs/concepts/effect-classes.md),
  [budgets](docs/concepts/budgets.md), [model roles](docs/concepts/roles.md).
- [GitHub issue triage guide](docs/guides/github-triage.md).
- [Databases](docs/databases.md), [threat model](docs/threat-model.md),
  [known limits](docs/limits.md).
- Reference: [settings](docs/reference/settings.md), [CLI](docs/reference/cli.md).
- [Changelog](CHANGELOG.md).

## Contributing and license

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first: every change maps to a
task in the spec, tests come first, and the gates must pass. Please follow the
[code of conduct](CODE_OF_CONDUCT.md) and report security issues as described in
[SECURITY.md](SECURITY.md).

Nuvaryn is released under the [MIT License](LICENSE).
