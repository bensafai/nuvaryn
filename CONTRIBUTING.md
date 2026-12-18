# Contributing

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
