# How Nuvaryn compares

Nuvaryn is narrow on purpose. It is not a general workflow engine and not a multi-agent framework.
The comparison below is a summary from each project's public documentation as we understand it.
Check their current docs before deciding.

| | Nuvaryn | Plain pydantic-ai | LangGraph | Temporal / DBOS | CrewAI, AutoGen | n8n, Zapier |
|---|---|---|---|---|---|---|
| Main job | Run proactive agents safely | Build agents | Build stateful agent graphs | Durable execution of any code | Coordinate several agents | Visual automation workflows |
| Triggers (webhooks, schedules) | Built in, signed, deduplicated | Bring your own | Through a platform or your own | Your own or the platform's | Bring your own | Built in |
| Durable state | Ledger in SQLite or PostgreSQL | None | Checkpointers | Core feature | Limited | Platform managed |
| Human approval of a plan | Core, bound to a plan hash | Tool approvals are possible | Interrupts | Signals, build it yourself | Varies | Approval steps |
| Exactly-once thinking for side effects | Effect classes, attempts, receipts, reconciliation | No | Nodes rerun on resume, idempotency is yours | Activities with retries, idempotency is yours | No | Varies |
| Hard spend cap enforced before requests | Yes, reserved worst case | Usage limits per run | Gateway spend policies (beta), can overshoot | No | No | No |
| Extra infrastructure | None (SQLite) or PostgreSQL | None | Optional platform | Temporal server, or PostgreSQL for DBOS | None | The platform |

## Closest relatives

These projects overlap most with Nuvaryn: each runs agents in the background and lets a human
approve actions. None of them combines all of the guarantees above.

| Project | Triggers | Runtime state | Human approval | Side-effect semantics | Spend control | Relation to the agent |
|---|---|---|---|---|---|---|
| Nuvaryn | Webhook, cron, polling, coalesced per work item | Relational ledger with fencing and leases | One hashed plan, all or nothing, with expiry | Effect classes, attempts, receipts, reconciliation | Reserved per run before each request | Leaves the pydantic-ai agent unchanged |
| pydantic-ai with Temporal, DBOS or Prefect | None built in | Engine state | Deferred tools, per tool call | Engine retries | Usage limits | Upstream itself |
| pydantic-ai-harness | Timers inside a session | None | Approval capabilities, per tool call | None | Spend limits | Upstream capabilities |
| LangGraph on LangSmith Agent Server | Cron and runs through the server API, no inbound webhooks | Graph checkpointer | `interrupt()` per node, resumed with `Command` | Node reruns from its start on resume, idempotency is yours | Gateway spend policies (beta), per organization or key, can overshoot | Own graph framework |
| Inngest AgentKit | Events, cron | Durable execution engine | `waitForEvent()` | Step replay, retries | Not documented | Own agent framework |
| Trigger.dev AI agents | Events, schedules | Engine internal | Waitpoint tokens | Engine retries | Not documented | Framework neutral |
| Agno AgentOS | Cron scheduler, API | Own database (sessions, runs, approvals) | `@approval` and `requires_confirmation`, per tool call | Idempotency key per run submission, retries can repeat tool writes | Token metrics, no cap documented | Own agent framework |

The main design difference is what a human approves. The projects above pause the running agent and
ask about one tool call or graph step. In Nuvaryn the agent finishes with a plan and cannot act. After a human
approves that exact plan, a deterministic executor carries it out, and the agent can no longer
change it. A durable execution engine retries steps, but it does not know whether an email already
went out before a crash. Effect classes and receipts answer that question.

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
