# Testing

Nuvaryn is built test first, and its CI never sends a request to a model provider.

## In your project

The generated project contains an offline end-to-end test. The `nuvaryn` pytest plugin is
installed with the package and gives you:

| Helper | Use |
|---|---|
| `make_fake_model` | A pydantic-ai `TestModel`/`FunctionModel` behind the real metering path |
| `ControllableClock` | Move time forward (`await clock.advance(3600)`) to test schedules, cooldowns, expiry and budget days |
| `signed_webhook_request` | Build a correctly signed webhook for any registered source |
| `FakeGitHub` | An in-memory GitHub for the triage example |
| `assert_plan_proposed`, `assert_no_side_effects`, `assert_run_budget_blocked` | Assertions on ledger state |

```text
uv run pytest
```

Real model calls in tests need an explicit `--nuvaryn-live` flag, and the generated CI template
never passes it.

## In the framework repository

From the repository root (pyright runs in strict mode):

```text
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run coverage run --branch --source=nuvaryn -m pytest
uv run coverage json && uv run python scripts/check_coverage.py
scripts/check_licenses.sh
```

To include PostgreSQL, point the suite at a server:

```text
export NUVARYN_TEST_POSTGRES_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/postgres
uv run pytest
```

What the suite proves, besides unit and contract tests:

| Test | What it proves |
|---|---|
| time to triage | A fresh `nvrn init --example github-triage` passes its suite in under 60 s, offline |
| duplicate effects | 1,000 fault-injected executions: zero duplicate effects for idempotent and reconcilable actions |
| stale holder | A worker with a stale fencing token writes nothing and sends nothing |
| budget overshoot | Spent plus reserved never exceeds the daily cap under concurrency and crashes |
| output ceilings | Every model request carries an output ceiling |
| self trigger | A simulated day with bot-authored webhook echoes starts zero runs |
| provider switch | Switching provider in settings only keeps the offline test green |
| webhook ack | 100 signed webhooks are all acknowledged within 10 s |
| simulated day | 24 simulated hours of schedules run with less than a second of real waiting |
| event dedup | 1,000 redeliveries and two schedulers produce zero duplicate events |
| conflicting decisions | 1,000 conflicting decision pairs: exactly one winner each |
| canaries | Canary secrets never appear in rows, logs, traces, CLI output or API responses |
| doc examples | Every code example in the docs and in the README runs |
| no network | A socket guard fails the suite on any connection to a model provider |

Measured at the end of Phase 1 on macOS with Python 3.15: 775 tests passing with PostgreSQL,
branch coverage 98.8% in domain packages and 92.2% elsewhere.
