<p align="center">
  <img src="docs/assets/banner.svg" alt="Nuvaryn: a trigger wakes an agent, the agent proposes a plan, a human approves it, an executor acts once, and the ledger records every step" width="820">
</p>

<p align="center">
  <a href="https://github.com/bensafai/nuvaryn/actions/workflows/ci.yml"><img src="https://github.com/bensafai/nuvaryn/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-3776ab" alt="Python 3.12+">
  <a href="https://ai.pydantic.dev/"><img src="https://img.shields.io/badge/built%20on-pydantic--ai-e92063" alt="Built on pydantic-ai"></a>
  <img src="https://img.shields.io/badge/tests-offline%2C%20no%20API%20key-2ea44f" alt="Tests run offline, no API key">
  <img src="https://img.shields.io/badge/status-alpha-orange" alt="Status: alpha">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License"></a>
</p>

# Nuvaryn

Nuvaryn is a runtime for AI agents that act on their own, without letting them act behind your
back.

An agent built with Nuvaryn wakes up when something happens: a webhook arrives, a schedule fires,
or someone hands it work. It reads what it needs, thinks, and writes down a plan. Then it stops. A
person looks at the plan and approves it, and only then does a small, boring piece of code (an
executor) change anything in the outside world. Every step is recorded in one database, the
ledger, so a crash never loses work and never repeats a side effect it should not repeat.

Your agents stay plain [pydantic-ai](https://ai.pydantic.dev/) `Agent` objects. Nuvaryn adds what
you need once an agent runs unattended: triggers, a durable ledger, budgets, approvals, safe
execution and an audit trail.

> **Status:** alpha. The runtime foundation is feature complete and tested (775 tests, offline),
> but not yet released on PyPI. See [Project status](#project-status) and the
> [roadmap](docs/roadmap.md).

## Who is this for

| You are | Start here |
|---|---|
| **A developer** who wants an agent to react to webhooks or schedules without babysitting it | [Try it](#try-it-in-five-minutes), then the [Quickstart](docs/quickstart.md) and the [GitHub triage guide](docs/guides/github-triage.md) |
| **Curious**, with or without a technical background | [The basics in four diagrams](docs/diagrams/basics.md) |
| **Learning how production agent systems work**: leases, fencing tokens, idempotency, approvals, offline evals | The [learning path](docs/learn.md): every concept linked to the code that implements it and the test that proves it |
| **A contributor** | [Contributing](#contributing): a five minute setup, `good first issue` labels and Discussions |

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

Nuvaryn has an answer to each of them, and to two more:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/diagrams/when-things-break-dark.svg">
  <img src="docs/assets/diagrams/when-things-break-light.svg" alt="When something goes wrong: Five typical failures of unattended AI, and what Nuvaryn does about each.">
</picture>

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/diagrams/big-idea-dark.svg">
  <img src="docs/assets/diagrams/big-idea-light.svg" alt="The AI proposes. A person decides: The AI prepares the work on its own. Nothing outside changes until someone says yes.">
</picture>

- The **agent** only reads and proposes. Its tools are read-only. Its output is a typed `Plan`.
- A **human** approves the exact plan, identified by a hash.
- An **executor** carries out approved actions, with idempotency keys, attempt records and
  receipts, so it knows whether something already happened.
- The **ledger** is the single source of truth for all of it. Any process can die at any moment
  and the next one continues from the rows.

More pictures, from the path of one event to the database tables:
[Nuvaryn in diagrams](docs/diagrams.md).

## Try it in five minutes

No API key, no database server, no network access to a model provider. You need
[uv](https://docs.astral.sh/uv/). Until the first PyPI release, run from a checkout:

```text
git clone https://github.com/bensafai/nuvaryn.git
cd nuvaryn
uv sync --all-extras
uv run pytest tests/integration/test_hello_world.py
```

The last line runs the hello world end to end, offline. That test creates a project, lets a fake model propose a plan, checks that nothing happened yet,
approves the plan, and checks that the executor ran exactly once. To walk the same loop by hand in
your own project, follow the [Quickstart](docs/quickstart.md). After the first release it starts
with:

```bash
uvx --from nuvaryn nvrn init hello --no-input
```

## A first look

This is the complete hello-world agent that `nvrn init` generates. It is a normal pydantic-ai
agent, a plan type, an executor, and a contract that tells Nuvaryn how to run them:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/diagrams/what-you-write-dark.svg">
  <img src="docs/assets/diagrams/what-you-write-light.svg" alt="What you write, what Nuvaryn does: You bring an agent, a plan type and an executor. The contract connects them.">
</picture>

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

- The agent's output is a `HelloPlan`, a list of typed actions. The model cannot write anything.
- `NoteExecutor` is the only code with a side effect, and it runs only after someone approved the
  exact plan.
- The contract caps the run: three requests, 1,000 output tokens, at most ten cents of worst-case
  spend.

## Examples

Each example is generated by `nvrn init`, runs offline and ships with its own tests.

| Command | Shows |
|---|---|
| `nvrn init hello` | Manual dispatch, plan, approval, one execution |
| `nvrn init hello --trigger schedule` | A cron trigger on a controllable clock: a simulated day runs in milliseconds, the same tick twice starts one run |
| `nvrn init demo --example github-triage` | Signed webhooks, read-only tools, an `idempotent` and a `reconcilable` executor, a lost response resolved by reconciliation instead of a second comment, and the agent ignoring its own echoes |

## Learn production agent patterns

Nuvaryn is small enough to read and strict enough to learn from. Each pattern below is a real,
tested part of the runtime. The [learning path](docs/learn.md) links every row to its code, its
concept page and the test that proves it.

| Pattern | The failure it prevents |
|---|---|
| Plans instead of write tools | A model acting on a misreading or a prompt injection |
| Ledger as the source of truth | Lost work after a crash |
| Leases and fencing tokens | Two workers both believing they own the same run |
| Attempts, receipts and effect classes | A side effect repeated after a crash |
| Plan hash approvals | Approving a plan that changed after you read it |
| Reserved worst-case budgets | Concurrent runs overshooting the daily spend cap |
| Untrusted input blocks, read-only clients | Webhook payloads steering the agent or reaching write tokens |
| Ports and adapters | Business rules tangled with SQL and HTTP |
| Offline tests with fake models and a fake clock | Slow, flaky, paid tests that never cover the crash paths |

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

## How Nuvaryn compares

Nuvaryn is narrow on purpose. It is not a general workflow engine and not a multi-agent framework.
The summary below comes from each project's public documentation as we understand it. The
[full comparison](docs/comparison.md) adds the closest relatives (pydantic-ai with Temporal or
DBOS, LangGraph on LangSmith, Inngest AgentKit, Trigger.dev, Agno AgentOS) and when to pick
something else.

| | Nuvaryn | Plain pydantic-ai | LangGraph | Temporal / DBOS | CrewAI, AutoGen | n8n, Zapier |
|---|---|---|---|---|---|---|
| Main job | Run proactive agents safely | Build agents | Build stateful agent graphs | Durable execution of any code | Coordinate several agents | Visual automation workflows |
| Triggers (webhooks, schedules) | Built in, signed, deduplicated | Bring your own | Through a platform or your own | Your own or the platform's | Bring your own | Built in |
| Durable state | Ledger in SQLite or PostgreSQL | None | Checkpointers | Core feature | Limited | Platform managed |
| Human approval of a plan | Core, bound to a plan hash | Tool approvals are possible | Interrupts | Signals, build it yourself | Varies | Approval steps |
| Exactly-once thinking for side effects | Effect classes, attempts, receipts, reconciliation | No | Nodes rerun on resume, idempotency is yours | Activities with retries, idempotency is yours | No | Varies |
| Hard spend cap enforced before requests | Yes, reserved worst case | Usage limits per run | Gateway spend policies (beta), can overshoot | No | No | No |
| Extra infrastructure | None (SQLite) or PostgreSQL | None | Optional platform | Temporal server, or PostgreSQL for DBOS | None | The platform |

The main design difference is what a human approves. Most tools pause the running agent and ask
about one tool call. In Nuvaryn the agent finishes with a plan and cannot act. After a human
approves that exact plan, a deterministic executor carries it out.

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

What comes next is in the [roadmap](docs/roadmap.md). Known limits are documented honestly in
[docs/limits.md](docs/limits.md).

## Documentation

- [Quickstart](docs/quickstart.md): ten minutes, no API key.
- [Nuvaryn in diagrams](docs/diagrams.md): [the basics](docs/diagrams/basics.md),
  [architecture](docs/diagrams/architecture.md), [lifecycle](docs/diagrams/lifecycle.md),
  [reliability and safety](docs/diagrams/reliability.md).
- [Learning path](docs/learn.md): production agent patterns, mapped to code and tests.
- Concepts: [triggers](docs/concepts/triggers.md),
  [work items](docs/concepts/work-items.md), [the ledger](docs/concepts/ledger.md),
  [the agent contract](docs/concepts/agent-contract.md),
  [approvals](docs/concepts/approvals.md),
  [effect classes](docs/concepts/effect-classes.md),
  [budgets](docs/concepts/budgets.md), [model roles](docs/concepts/roles.md).
- [Design and architecture](docs/design.md): user stories, state machines, the path of one event,
  package layout.
- [Deployment](docs/deployment.md): processes, databases, configuration, a single-VPS setup.
- [Testing](docs/testing.md): the pytest plugin and what the framework suite proves.
- [GitHub issue triage guide](docs/guides/github-triage.md).
- [Databases](docs/databases.md), [threat model](docs/threat-model.md),
  [known limits](docs/limits.md), [FAQ](docs/faq.md).
- Reference: [settings](docs/reference/settings.md), [CLI](docs/reference/cli.md).
- [Roadmap](docs/roadmap.md), [changelog](CHANGELOG.md).

## Contributing

Contributions are welcome, from typo fixes to new adapters.

- Issues labelled
  [`good first issue`](https://github.com/bensafai/nuvaryn/labels/good%20first%20issue) are
  small, self-contained and name the files to touch.
- Questions and ideas go to [Discussions](https://github.com/bensafai/nuvaryn/discussions).
- [CONTRIBUTING.md](CONTRIBUTING.md) gets you from clone to a green test run in five minutes,
  locally or in a dev container.

Please follow the [code of conduct](CODE_OF_CONDUCT.md) and report security issues as described
in [SECURITY.md](SECURITY.md).

## License

Nuvaryn is released under the [MIT License](LICENSE).
