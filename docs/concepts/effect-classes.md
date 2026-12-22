# Effect classes

An executor's call can end in a way nobody can interpret: the request went out, and then the
connection dropped, or the process died before it wrote down the answer. Did the comment get posted
or not? Nuvaryn cannot know in general. Instead, each action type declares how risky a second
attempt would be. That is its **effect class**.

| Effect class | Meaning | After an ambiguous outcome |
|---|---|---|
| `idempotent` | Sending twice has the same effect as sending once (adding a label). | Send again with the same idempotency key. |
| `reconcilable` | Sending twice would duplicate, but the executor can look up whether the first attempt landed (a comment with a hidden marker). | Call `reconcile` first. Applied: done. Not applied: send again. Unknown: back off, then ask a person. A last allowed send that ends ambiguous is still looked up once. |
| `unsafe` | Neither of the above (sending an email). | Stop in `reconciliation_required`. A person decides. Never retried automatically. |

The default is `unsafe`. You have to opt in to automatic retries by declaring a safer class.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/crash-safe-send-dark.svg">
  <img src="../assets/diagrams/crash-safe-send-light.svg" alt="A crash between sending and knowing: Did the request arrive? The effect class of the action says what is safe to do next.">
</picture>

## The executor interface

An executor is any class with these methods. Nuvaryn calls them only for approved actions:

```text
check_preconditions(params, ctx) -> PreconditionResult(ok, reason) | RetryableFailure
send(params, ctx)                -> Success | RetryableFailure | PermanentFailure | Ambiguous
reconcile(params, ctx)           -> Applied | NotApplied | Undetermined   (reconcilable only)
```

`ctx` carries the `idempotency_key` (stable across attempts of one execution), the attempt number,
the plan hash and a deadline. `send` should return `Ambiguous` when it cannot tell whether the
effect happened, for example after a timeout or a 5xx response. Return `RetryableFailure` only when
you know nothing happened, such as a refused connection or a rate limit. Its optional
`retry_after_s` delays the next attempt by at least that long. Any other return value counts as
`Ambiguous`.

Preconditions run immediately before each attempt. If the issue was closed in the meantime, the
action and every later action of the plan end as `skipped_precondition`, and nothing is sent.

A check that cannot be evaluated is different from one that says no. When it returns
`RetryableFailure`, raises or takes longer than `executor.call_timeout_s`, nothing is sent and the
action is tried again with backoff. This counts as an attempt, so it ends as `failed` after
`executor.max_attempts`.

When an action ends as `failed`, the later actions of its plan also end as `skipped_precondition`,
with the reason `earlier action failed`.

## Attempts and receipts

Every send is bracketed by two ledger writes:

1. An `execution_attempts` row, written in a transaction that also re-checks the fencing token.
2. An `execution_receipts` row with the result, written after the response.

If the ledger is briefly unreachable, the receipt is retried for up to 45 seconds, so a confirmed
effect is not sent again.

An attempt without a receipt is, by definition, an ambiguous outcome. When a worker reclaims an
execution and finds one, it applies the table above. That is how a crash between "sent" and
"recorded" never turns into a silent duplicate for `idempotent` and `reconcilable` actions.

## Resolving by hand

An execution in `reconciliation_required` blocks the later actions of its plan until someone looks:

```text
nvrn executions resolve 31 --applied --reason "comment is there"
nvrn executions resolve 31 --not-applied --reason "nothing was posted"
```

`--applied` marks it succeeded. `--not-applied` puts it back to `pending`, and the executor sends it
again.

## How the GitHub comment executor reconciles

The GitHub comment executor appends a hidden HTML comment to every body it posts:

```text
<!-- nuvaryn:idempotency-key:<key> -->
```

`reconcile` lists the issue's comments and looks for that marker, but only in comments written by
the bot's own account. A user who quotes the marker in their own comment cannot make Nuvaryn believe
the post already happened.
