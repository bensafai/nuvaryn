# Lifecycle in four diagrams

What happens to an event, a run, an approval and an execution. The state names are the ones you see
in `nvrn runs show` and in the database. Back to [all diagrams](../diagrams.md).

## The path of one event

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/one-event-dark.svg">
  <img src="../assets/diagrams/one-event-light.svg" alt="The path of one event: A GitHub issue from webhook to comment, including the echo that is dropped.">
</picture>

Time runs from top to bottom, one coloured band per phase. Three things are easy to miss:

- GitHub gets its `202` right after the event is stored, long before any model is called.
- Nothing connects *Think* to *Decide* except a row in the ledger. The reviewer can answer hours
  later, and the worker may have been restarted in between.
- The last band is the echo. The new comment triggers a webhook of its own. The dispatcher
  recognises the bot as its author and drops it, so the agent does not answer itself.

More: [design and architecture](../design.md#user-journey), the same path in words.

## What happens to an incoming event

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/event-outcomes-dark.svg">
  <img src="../assets/diagrams/event-outcomes-light.svg" alt="What happens to an incoming event: The dispatcher asks five questions in this order. Every event gets one outcome.">
</picture>

This is the diagram to open when an event did not start a run. Go down the left side until a
question sends you to the right. The name you find there is the outcome stored with the event.

`coalesced` and `capped` are grey because nothing is lost: the event waits for a run that will take
it along. The red outcomes are final.

More: [triggers](../concepts/triggers.md), [work items](../concepts/work-items.md).

## Run lifecycle

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/run-states-dark.svg">
  <img src="../assets/diagrams/run-states-light.svg" alt="Run lifecycle: A run is one piece of thinking. It ends with a plan, without one, or with a reason.">
</picture>

A run turns events into a plan, and it can wait for two different things: `queued`
waits for a free slot, `budget_blocked` waits for money. The dashed arrow is the way back after a
crash. The next worker takes the run over, up to three attempts by default.

`proposed` is the end of the run but not of the work. From here the approval takes over.

More: [the ledger](../concepts/ledger.md), [budgets](../concepts/budgets.md).

## Approval and execution lifecycle

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/approval-execution-dark.svg">
  <img src="../assets/diagrams/approval-execution-light.svg" alt="Approval and execution lifecycle: Approving a plan creates its executions in the same transaction.">
</picture>

On the left, one approval per plan. On the right, one execution per action. The green arrow between
them is a single transaction, so there is never an approved plan without its executions.

`reconciliation_required` is the state that needs you. The request went out, the answer never came
back, and Nuvaryn cannot find out on its own. You look, then tell it whether the action happened,
with `nvrn executions resolve`. The same command with `--abandon` ends the action and the rest of its
plan.

More: [approvals](../concepts/approvals.md), [effect classes](../concepts/effect-classes.md).

## Next

[Reliability and safety](reliability.md): why these states survive crashes and hostile input.
