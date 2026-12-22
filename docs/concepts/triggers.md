# Triggers

A proactive agent is one that starts without a chat message. In Nuvaryn something outside the agent
decides that there is work: a **trigger**. Phase 1 has three kinds.

| Kind | Where events come from | Declared as |
|---|---|---|
| Webhook | `POST /webhooks/{source}/{instance}` on `nvrn serve` or `nvrn dev`, signature-checked | `{"kind": "webhook", "source": "github", "event_types": ["issues.opened"]}` |
| Schedule | `nvrn scheduler`, one event per cron tick | `{"kind": "schedule", "name": "daily", "cron": "0 7 * * *", "timezone": "Europe/Berlin"}` |
| Manual | `nvrn dispatch <agent>` or `POST /api/v1/dispatch` | always allowed, `{"kind": "manual"}` to make it explicit |

## Every event is stored before anything else happens

Whatever the source, the first thing Nuvaryn does is insert a row into `trigger_events`, keyed by
`(source, delivery_id)`. A webhook gets its `202 Accepted` only after that insert has committed, so
an event is never acknowledged and then lost. A redelivered webhook, or a second scheduler instance
firing the same tick, hits the unique key and is stored once.

Webhooks are verified before the insert. An invalid signature gets `401` and leaves no row. Each
source accepts up to two secrets at once, so you can rotate a secret without downtime.

## Every event gets exactly one outcome

The dispatcher reads stored events in order and gives each one a final state:

| Outcome | Meaning |
|---|---|
| `dispatched` | A new run was queued. |
| `coalesced` | A run for the same work item was already waiting or running, so the event joined it. See [work items](work-items.md). |
| `capped` | The work item already had its maximum number of runs today. |
| `skipped_guard` | The agent's guard returned false. No run, no model call. |
| `dropped_self_authored` | The event was caused by Nuvaryn's own bot account. |
| `dropped_unbound` | No enabled agent listens for this event type. |

The questions behind these outcomes, in the order they are asked:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/event-outcomes-dark.svg">
  <img src="../assets/diagrams/event-outcomes-light.svg" alt="What happens to an incoming event: The dispatcher asks five questions in this order. Every event gets one outcome.">
</picture>

`dropped_self_authored` is what keeps an agent from talking to itself. When the triage agent posts a
comment, GitHub sends an `issue_comment.created` webhook back. Its actor is the bot account listed
in `ingestion.bot_identities`, so the dispatcher drops it before any agent sees it.

## Guards

A guard is a small, pure function that decides whether an event deserves a run at all. It runs in
the dispatcher, so it must be fast and must not do I/O or call a model:

```python
from nuvaryn.ingestion.domain.events import GuardEvent


def guard(event: GuardEvent) -> bool:
    """Skip issues opened by dependabot. Pure: no I/O, no model call."""
    return event.actor != "dependabot[bot]"
```

Point the contract's `guard` field at it, for example `"app.agents.triage:guard"`. A guard slower
than `dispatch.guard_warn_ms` is logged as a warning. A guard that raises skips the event with the
reason `guard_error`, and an `async` guard is refused at registration.

A work key has at most 512 characters. An event with a longer one is skipped with the reason
`work_key_unresolvable`.

## Testing triggers

`nvrn simulate tests/fixtures/issues_opened.json` replays a recorded webhook through the whole
pipeline on a temporary ledger with fake models. The test plugin gives you `signed_webhook` to build
correctly signed requests, and a controllable `clock` so schedule tests run in milliseconds.
