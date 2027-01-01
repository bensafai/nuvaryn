# Changelog

All notable changes follow [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

Run `nvrn migrate` after the update: revision 0003 adds the table `execution_resolutions`.

### Added

- `nvrn executions list` and `GET /api/v1/executions`, filtered by state, find plans that wait for an
  operator.
- `nvrn executions resolve --abandon` and the resolution `abandoned` end an action and the rest of its
  plan.
- Every operator decision on an execution is kept with its reason. `nvrn runs show` prints them, with
  the reasons and errors of each action.
- `NVR-A014` refuses an executor without `check_preconditions` or `send`.
- `approvals list` has `--limit` and says when there may be more.

### Changed

- Approved plans of one work item run in the order they were proposed.
- Approved plans of a disabled agent wait until it is enabled again. They used to end as `failed`.
- A newer run that ends as `completed_noop` expires an older pending approval.
- A refusal because of expiry names the cause, `timeout` or `superseded`.
- The hook `action_executed` also fires for skipped actions and operator resolutions.
- `approvals.expiry_h` is at most 8760, `executor.max_attempts` at most 100, and both backoff settings
  at most 86400. Larger values are refused at startup.

### Fixed

- A precondition that fails after an ambiguous attempt no longer reports the action as skipped. It
  stops in `reconciliation_required`.
- Secrets from the settings are removed from executor errors before these are stored.
- Reconciliation waits as long as a rate limit asks for.
- `nvrn runs show` shows an approval past its expiry as `expired`.
- Plans of expired approvals are pruned when `approvals.expiry_sweep` is off.
- A slow `action_executed` hook is no longer cancelled by the heartbeat of its execution.
- After `--not-applied` at the attempt limit, an action whose send could not start returns to
  `reconciliation_required` instead of ending as `failed`.
- Approving a plan of a disabled agent keeps the declared effect classes instead of `unsafe`. An
  agent that does not load no longer blocks approvals of other agents.
- Executors may return numbers or exceptions as references, errors and reasons.
- `NVR-A014` and `NVR-A007` also find methods that are only inherited from `ExecutorAdapter`.

## [0.1.0] - 2026-12-31

First release: Phase 1, the proactive runtime foundation. Its status is alpha.

Verified on 2026-12-31: the CI matrix (Linux, macOS and Windows with Python 3.12 to 3.15) is green,
with the coverage thresholds, import-boundary tests, license check and PostgreSQL 17 suite.

### Added

- Project skeleton, toolchain and CI gates: ruff, pyright strict, branch coverage per layer
  (domain ≥ 90%, other ≥ 80%), import-boundary tests, license check, OpenAPI drift check.
- Ledger on SQLite and PostgreSQL with Alembic migrations: trigger events, work items, runs with
  fenced and conditional writes, transcripts, budgets with reservations, call records and spend
  entries, plans, approvals, executions with attempts and receipts, process leases.
- Agent contract (`AgentContract`, `Plan`, `ActionType`) for plain pydantic-ai agents, checked at
  registration with `NVR-A0xx` codes. Unsupported capabilities, durability wrappers and tools that
  ask for approval are rejected.
- Triggers: signed webhooks (`POST /webhooks/{source}/{instance}`), schedules, manual dispatch,
  guards, coalescing, cooldowns, daily caps, self-authored event drop and deduplication.
- Metered model access: output ceilings on every request, write-ahead call records, daily budget
  cap with worst-case reservations, price snapshot with overrides and fallback price, provider
  fallback chains per role, offline mode.
- Human-in-the-loop approvals bound to the plan hash, through the CLI and the control API
  (`/api/v1`), with expiry, supersession and one winner per conflicting decision.
- Executors behind approved plans only, with effect classes (`idempotent`, `reconcilable`,
  `unsafe`), idempotency keys, attempt and receipt records, reconciliation and the
  `reconciliation_required` state for ambiguous unsafe outcomes.
- Runtime roles `nvrn dev`, `serve`, `worker` and `scheduler`, graceful shutdown, a singleton
  worker lease on SQLite, retention pruning, lifecycle hooks, OpenTelemetry run spans.
- CLI `nvrn`: init (with the `github-triage` example), make:agent, migrate, agents:check,
  config:show, doctor, dispatch, approvals, executions, runs, ledger:prune, simulate.
- GitHub triage reference application: read-scoped client for the agent, labels as an idempotent
  action, comments as a reconcilable action with a hidden idempotency marker.
- Test plugin for projects: signed webhook requests, controllable clock, fake models and the
  assertion helpers. A socket guard keeps the framework suite away from model providers.
- Documentation: quickstart, concept pages, GitHub triage guide, threat model, known limits, and
  generated settings and CLI references, all executed or parsed by the docs test. Another test
  follows the quickstart chapter on your own agent step by step in a fresh project. It replaces the
  planned usability study with five developers, which has not been run.

### Fixed

- `nvrn` starts without an OS user name, as in a container with an arbitrary UID. A decision then
  needs `cli.operator_identity`.
- A process on SQLite no longer hangs on shutdown when a statement was cancelled while it ran.
- Concurrent SQLite writers wait up to 30 s for the write lock instead of failing with
  `database is locked` after 5 s.
- Timezones resolve on Windows and in slim containers, which have no system timezone database:
  `tzdata` is now a dependency.
- The OpenAPI document no longer differs between Python versions.
- Under `models.offline` the role models are an offline stand-in instead of the provider model, so
  `nvrn dev` runs end to end under the test profile without an API key.
- The generated test profile sets a zero fallback price, so the placeholder model name no longer
  fails runs with `UnpricedModel`.
- An unpriced model now ends a run as `failed_limit` with `metering_refused` instead of
  `unhandled_error`.
- A failing run, precondition check, malformed event text or short database outage no longer ends
  the worker process. Failed steps are logged and retried with backoff, and heartbeats retry until
  the lease expires.
- A run whose worst case exceeds the whole daily cap ends `failed_limit` instead of blocking every
  later run, and a run that ends with `attempts_exhausted` is no longer queued again.
- Approved GitHub actions survive rate limits and failed precondition reads: they are retried after
  the wait GitHub asks for. Comments without a user no longer break reads or reconciliation.
- Blank webhook secrets are refused, non-ASCII signatures answer 401, and bot logins match in any
  case.
- A `work_key` with a format spec or conversion (`{number:d}`, `{host!r}`) is reported as
  `NVR-A009`.
- An idempotency key of a manual dispatch counts per agent, not across all agents.
- `nvrn approvals approve` and `reject` fire the `approval_decided` hook.
- `nvrn simulate` and the `runtime` fixture hand agents with an `embedding_role` an embedder.
- The executor generated by `nvrn make:agent` follows the executor interface.
- `nvrn dev` survives files that vanish during its source scan, and migrations run from paths that
  contain a percent sign.
- The generated hello executor validates its JSON params instead of reading attributes of a dict.
- An ambiguous last allowed send of a `reconcilable` action is reconciled once before it needs an
  operator, and an interrupted reconcile no longer counts as an ambiguous send.
- When an action of a plan fails, its later actions end as `skipped_precondition` instead of
  staying pending forever.
- With `dispatch.coalescing` disabled, a run takes only the events that arrived before it was
  created. Later events start a follow-up run.
- A worker that lost its claim can no longer close the call record of its old attempt.
- `nvrn agents:check` also checks configured agents that are not enabled.
- `nvrn make:migration` prints the existing head revision while it is empty and unapplied instead
  of adding another empty one.
- The weekly check against the newest allowed dependencies installs the extras that type checking
  needs, and the Windows shutdown tests wait until the role is up instead of a fixed time.
- The simulated-day test limits the time spent waiting instead of the wall time, so a slow machine
  no longer fails it.
