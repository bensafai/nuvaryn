# Work items

GitHub sends a webhook when an issue is opened, another when it is edited a minute later, and a
third when someone adds a label. Running the agent three times would cost three times as much and
could produce three conflicting plans. A **work item** groups events that are about the same thing,
so the agent looks at that thing once with all the news.

## The work key

Each contract declares a `work_key` format, built from fields of the normalized event:

```text
triage:{host}/{owner}/{repo}#{number}
```

Every event that produces the same key belongs to the same work item. The key must contain the
source instance (`{host}` or `{source_instance}`), so issue 42 on github.com and issue 42 on your
GitHub Enterprise server never collide.

## At most one active run per work item

A database constraint allows only one run per work item in the states `queued`, `budget_blocked` or
`running`. That gives three cases when a new event arrives:

- No active run: a new run is queued. The event is `dispatched`.
- A run is queued but has not started: the event joins it. Both events become the run's input.
- A run is already running: the event is remembered. When the run ends, one follow-up run starts
  and receives every event that arrived in the meantime, ordered by event time.

So three quick events produce at most two runs, never three, and never two at the same time.

With `dispatch.coalescing = false` a queued run takes only the events that arrived before it was
created. Later ones wait for the follow-up run, even if the first run has not started yet.

## Cooldown and the daily cap

Two settings stop a busy work item from burning the budget:

- `dispatch.cooldown_s` (default 300): a new run of the same work item starts no earlier than this
  long after the previous run started. Later events never push it further back.
- `dispatch.daily_run_cap` (default 10): after this many runs of one work item in a budget day,
  further events are `capped`. The first housekeeping pass of the next day starts exactly one
  catch-up run if anything is still pending.

## Versions instead of flags

Internally a work item has two counters: `pending_version` goes up with every event, and
`processed_version` records what the last finished run saw. A follow-up is due exactly when
`pending_version > processed_version`. Counters survive crashes and need no cleanup job, which a
boolean "dirty" flag would not.
