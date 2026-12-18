# Contributing

## Five minutes to a green test run

You need [uv](https://docs.astral.sh/uv/). No API key, no database server: the suite runs offline.

```text
git clone https://github.com/bensafai/nuvaryn.git
cd nuvaryn
uv sync --locked --extra telemetry --extra openai
uv run pytest -q -m "not postgres"
```

Prefer not to install anything? Open the repository in a dev container (VS Code "Reopen in
Container", or a GitHub Codespace). `.devcontainer/` installs uv and the dependencies for you.

## Where to start

- Issues labelled
  [`good first issue`](https://github.com/bensafai/nuvaryn/labels/good%20first%20issue) name the
  files to touch and say when the work is done.
- New to the codebase? The [learning path](docs/learn.md) maps each part of the runtime to its
  code and its tests, and [design](docs/design.md) shows how the packages fit together.
- Questions and ideas: [Discussions](https://github.com/bensafai/nuvaryn/discussions).

## Rules

1. Open an issue first for anything larger than a small fix, so the design can be agreed on.
2. Write the test first and watch it fail. CI is offline: no real model requests.
3. Run the gates from the repository root: `uv run ruff check .`, `uv run ruff format --check .`,
   `uv run pyright`, `uv run coverage run --branch --source=nuvaryn -m pytest`,
   `uv run coverage json`, `uv run python scripts/check_coverage.py`,
   `scripts/check_licenses.sh`. Use `coverage run`, not `pytest --cov`: the pytest plugin imports
   `nuvaryn` before pytest-cov starts and module-level lines would count as missed.
4. Commit subject: `<type>: <description>` with type one of feat, fix, refactor, test, docs,
   chore, build, migration.
5. Dependencies must be MIT-compatible and upper-bounded.
