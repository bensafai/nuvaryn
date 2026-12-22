# Learning path: production patterns for AI agents

Most agent tutorials stop when the model answers. The hard part starts after that: the agent runs
unattended, a worker crashes halfway, two workers race, a webhook carries a prompt injection, and
the bill arrives. Nuvaryn is a small, strictly tested runtime that solves exactly these problems,
so you can read how each one is solved and break it on purpose to see the test catch it.

Everything here runs offline. You never need an API key.

## Setup

```text
git clone https://github.com/bensafai/nuvaryn.git
cd nuvaryn
uv sync --all-extras
uv run pytest -q
```

The last line runs the whole suite, offline.

## Suggested route

1. Run the [Quickstart](quickstart.md) and walk one plan through approval by hand.
2. Look at the [lifecycle](diagrams/lifecycle.md) and
   [reliability](diagrams/reliability.md) diagrams to see how the parts fit together.
3. Read the concept pages in the order of the [index](index.md#concepts).
4. Work through the table below, top to bottom. For each row, read the concept page, then the
   code, then run the test.
5. Pick an exercise from [Break it on purpose](#break-it-on-purpose).

## Patterns, code and proof

Links point into the repository on GitHub.

| # | Pattern | Read | Code | Test that proves it |
|---|---|---|---|---|
| 1 | Agent loop vs. deterministic executor: the model proposes, code acts | [Approvals](concepts/approvals.md) | [`agents/runner.py`][runner], [`governance/executor_loop.py`][exloop] | [`test_plan_outcomes.py`][t-plan] |
| 2 | Proactive triggers, verified and deduplicated | [Triggers](concepts/triggers.md) | [`ingestion/webhook.py`][webhook], [`ingestion/dispatcher.py`][dispatcher] | [`test_event_dedup.py`][t-dedup], [`test_self_trigger.py`][t-self] |
| 3 | Scheduling on a controllable clock | [Triggers](concepts/triggers.md) | [`ingestion/domain/schedule.py`][schedule], [`testing/clock.py`][clock] | [`test_simulated_day.py`][t-day] |
| 4 | Work items: many events, one run | [Work items](concepts/work-items.md) | [`orchestration/domain/work_item.py`][workitem] | [`test_work_item.py`][t-workitem] |
| 5 | The ledger as the single source of truth | [The ledger](concepts/ledger.md) | [`adapters/ledger/schema.py`][schema], [`adapters/ledger/repo.py`][repo] | [`test_restart_survival.py`][t-restart] |
| 6 | Leases and fencing tokens | [The ledger](concepts/ledger.md) | [`adapters/ledger/repo.py`][repo], [`orchestration/worker.py`][worker] | [`test_stale_holder.py`][t-stale], [`test_fencing.py`][t-fencing] |
| 7 | Attempts, receipts and effect classes | [Effect classes](concepts/effect-classes.md) | [`governance/domain/execution_policy.py`][policy], [`governance/executor_loop.py`][exloop] | [`test_duplicate_effects.py`][t-dup], [`test_github_comment_crash.py`][t-crash] |
| 8 | Human-in-the-loop approval bound to a plan hash | [Approvals](concepts/approvals.md) | [`governance/domain/approval.py`][approval], [`governance/domain/plan_hash.py`][planhash] | [`test_conflicting_decisions.py`][t-conflict] |
| 9 | Budgets reserved before the request | [Budgets](concepts/budgets.md) | [`orchestration/domain/budget.py`][budget], [`routing/domain/worst_case.py`][worst], [`routing/metering.py`][metering] | [`test_budget_overshoot.py`][t-budget], [`test_output_ceilings.py`][t-ceil] |
| 10 | Least privilege and untrusted input | [Threat model](threat-model.md) | [`agents/untrusted.py`][untrusted], [`agents/checks.py`][checks], [`adapters/github/read_client.py`][readclient] | [`test_untrusted.py`][t-untrusted], [`test_canaries.py`][t-canaries] |
| 11 | Model roles and provider fallback | [Model roles](concepts/roles.md) | [`routing/roles.py`][roles] | [`test_fallback.py`][t-fallback], [`test_provider_switch.py`][t-switch] |
| 12 | Ports and adapters, a pure domain | [Design](design.md#solution-architecture) | [`orchestration/ports.py`][ports], every `domain/` package | [`test_import_boundaries.py`][t-bound] |
| 13 | Observability: hooks, logs, spans | [Design](design.md) | [`hooks.py`][hooks], [`routing/telemetry.py`][telemetry] | [`test_telemetry.py`][t-telemetry] |
| 14 | Offline tests with fake models | [Testing](testing.md) | [`testing/plugin.py`][plugin], [`testing/runtime.py`][truntime] | [`test_no_network.py`][t-net] |

## Leases and fencing tokens in one paragraph

TODO(human)

## Break it on purpose

The fault suites are selected by pytest markers, so each one runs in seconds:

```text
uv run pytest -m stale_holder -v
uv run pytest -m duplicate_effects -v
uv run pytest -m budget_overshoot -v
uv run pytest -m conflicting_decisions -v
uv run pytest -m self_trigger -v
```

Exercises. Make the change, run the marker, read the failure, then revert:

1. **Remove a fence.** In the ledger repository, drop the fencing token condition from one
   conditional update on runs. Which test fails, and what would have happened in production?
2. **Trust the retry.** In the execution policy, treat an ambiguous outcome of a `reconcilable`
   action like an `idempotent` one. How many duplicate comments does the fault suite count?
3. **Count afterwards.** Make a run reserve nothing before it starts. Does the overshoot test
   still pass with one worker? With several?
4. **Ask the agent for approval.** Give the hello agent a tool with `requires_approval=True` and
   run `nvrn agents:check`. Which `NVR-A0xx` code refuses it, and why does Nuvaryn approve plans
   instead of single tool calls? Then think about a tool that simply writes without asking: no
   static check can see that, which is why read-only clients matter.
5. **Echo chamber.** Remove the bot from `ingestion.bot_identities` in the triage example. What
   does the self-trigger test see?

## Further reading

- [Design and architecture](design.md): the state machines and the path of one event.
- [Known limits](limits.md): where the guarantees end, stated plainly.

[runner]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/agents/runner.py
[exloop]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/governance/executor_loop.py
[webhook]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/ingestion/webhook.py
[dispatcher]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/ingestion/dispatcher.py
[schedule]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/ingestion/domain/schedule.py
[clock]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/testing/clock.py
[workitem]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/orchestration/domain/work_item.py
[schema]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/adapters/ledger/schema.py
[repo]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/adapters/ledger/repo.py
[worker]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/orchestration/worker.py
[policy]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/governance/domain/execution_policy.py
[approval]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/governance/domain/approval.py
[planhash]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/governance/domain/plan_hash.py
[budget]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/orchestration/domain/budget.py
[worst]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/routing/domain/worst_case.py
[metering]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/routing/metering.py
[untrusted]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/agents/untrusted.py
[checks]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/agents/checks.py
[readclient]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/adapters/github/read_client.py
[roles]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/routing/roles.py
[ports]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/orchestration/ports.py
[hooks]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/hooks.py
[telemetry]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/routing/telemetry.py
[plugin]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/testing/plugin.py
[truntime]: https://github.com/bensafai/nuvaryn/blob/main/src/nuvaryn/testing/runtime.py
[t-plan]: https://github.com/bensafai/nuvaryn/blob/main/tests/integration/test_plan_outcomes.py
[t-dedup]: https://github.com/bensafai/nuvaryn/blob/main/tests/integration/test_event_dedup.py
[t-self]: https://github.com/bensafai/nuvaryn/blob/main/tests/integration/test_self_trigger.py
[t-day]: https://github.com/bensafai/nuvaryn/blob/main/tests/integration/test_simulated_day.py
[t-workitem]: https://github.com/bensafai/nuvaryn/blob/main/tests/unit/orchestration/test_work_item.py
[t-restart]: https://github.com/bensafai/nuvaryn/blob/main/tests/integration/test_restart_survival.py
[t-stale]: https://github.com/bensafai/nuvaryn/blob/main/tests/fault/test_stale_holder.py
[t-fencing]: https://github.com/bensafai/nuvaryn/blob/main/tests/contract/ledger/test_fencing.py
[t-dup]: https://github.com/bensafai/nuvaryn/blob/main/tests/fault/test_duplicate_effects.py
[t-crash]: https://github.com/bensafai/nuvaryn/blob/main/tests/integration/test_github_comment_crash.py
[t-conflict]: https://github.com/bensafai/nuvaryn/blob/main/tests/integration/test_conflicting_decisions.py
[t-budget]: https://github.com/bensafai/nuvaryn/blob/main/tests/fault/test_budget_overshoot.py
[t-ceil]: https://github.com/bensafai/nuvaryn/blob/main/tests/integration/test_output_ceilings.py
[t-untrusted]: https://github.com/bensafai/nuvaryn/blob/main/tests/unit/agents/test_untrusted.py
[t-canaries]: https://github.com/bensafai/nuvaryn/blob/main/tests/integration/test_canaries.py
[t-fallback]: https://github.com/bensafai/nuvaryn/blob/main/tests/unit/routing/test_fallback.py
[t-switch]: https://github.com/bensafai/nuvaryn/blob/main/tests/integration/test_provider_switch.py
[t-bound]: https://github.com/bensafai/nuvaryn/blob/main/tests/architecture/test_import_boundaries.py
[t-telemetry]: https://github.com/bensafai/nuvaryn/blob/main/tests/unit/routing/test_telemetry.py
[t-net]: https://github.com/bensafai/nuvaryn/blob/main/tests/integration/test_no_network.py
