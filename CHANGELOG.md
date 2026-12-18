# Changelog

All notable changes follow [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

First release candidate of Phase 1, the proactive runtime foundation. The package version
stays `0.1.0.dev0` until the release is cut.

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
  generated settings and CLI references, all executed or parsed by the docs test.

### Fixed

- Under `models.offline` the role models are an offline stand-in instead of the provider model, so
  `nvrn dev` runs end to end under the test profile without an API key.
- The generated test profile sets a zero fallback price, so the placeholder model name no longer
  fails runs with `UnpricedModel`.
- An unpriced model now ends a run as `failed_limit` with `metering_refused` instead of
  `unhandled_error`.
- The generated hello executor validates its JSON params instead of reading attributes of a dict.
