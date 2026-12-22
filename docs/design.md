# Design and architecture

How Nuvaryn is built and why: the stories it was built for, its core ideas, the state
machines of runs, approvals and executions, and the package layout. For a visual tour, see
[Nuvaryn in diagrams](diagrams.md).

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

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/run-states-dark.svg">
  <img src="assets/diagrams/run-states-light.svg" alt="Run lifecycle: A run is one piece of thinking. It ends with a plan, without one, or with a reason.">
</picture>

### Approval and execution lifecycle

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/approval-execution-dark.svg">
  <img src="assets/diagrams/approval-execution-light.svg" alt="Approval and execution lifecycle: Approving a plan creates its executions in the same transaction.">
</picture>

### The path of one event

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/one-event-dark.svg">
  <img src="assets/diagrams/one-event-light.svg" alt="The path of one event: A GitHub issue from webhook to comment, including the echo that is dropped.">
</picture>

## Solution architecture

Nuvaryn is one Python package organised as a small set of bounded contexts. Each context has a
pure `domain/` package (only stdlib and pydantic, fully unit tested) and talks to the others
through ports. Adapters implement the ports for SQL, GitHub and the mocks.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/modules-dark.svg">
  <img src="assets/diagrams/modules-light.svg" alt="Inside the package: Package view: five contexts with pure rules, connected only through ports.">
</picture>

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
