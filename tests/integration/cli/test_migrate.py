"""`nvrn migrate`, `migrate:status`, `make:migration`."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

import anyio
import pytest
from sqlalchemy import URL, inspect, make_url
from typer.testing import CliRunner

from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.cli.main import app
from nuvaryn.runtime.roles import PendingMigrations, ledger_engine, require_current_schema
from nuvaryn.settings import load_settings
from nuvaryn.testing.databases import database_url, engine_for

TOML = '[budget]\ndaily_cap_usd = "5"\n[database]\nurl = "sqlite+aiosqlite:///./var/ledger.db"\n'


def _cli(
    root: Path, *args: str, toml: str = TOML, env: dict[str, str] | None = None
) -> tuple[int, str, str]:
    (root / "nuvaryn.toml").write_text(toml, encoding="utf-8")
    result = CliRunner().invoke(
        app,
        ["--settings", str(root / "nuvaryn.toml"), *args],
        env={"NUVARYN_PROFILE": "dev", **(env or {})},
    )
    return result.exit_code, result.stdout, result.stderr


async def _tables(db: Path) -> set[str]:
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{db}")
    async with engine.connect() as conn:
        names = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    await engine.dispose()
    return names


CREATE_NOTES = 'op.create_table("app_notes", sa.Column("id", sa.Integer, primary_key=True))'


def _add_project_table(root: Path) -> None:
    [script] = (root / "migrations" / "versions").glob("*.py")
    upgrade = '    """Upgrade schema."""\n    '
    source = script.read_text(encoding="utf-8").replace(upgrade + "pass", upgrade + CREATE_NOTES)
    script.write_text(source, encoding="utf-8")


def test_status_on_new_project_lists_pending_and_exits_5(tmp_path: Path) -> None:
    code, out, err = _cli(tmp_path, "--json", "migrate:status")
    assert code == 5
    status = json.loads(out)
    assert status["framework"]["current"] is None
    assert status["framework"]["pending"]
    assert status["project"] is None
    assert "nvrn migrate" in err


def test_make_migration_and_migrate_use_separate_version_tables(tmp_path: Path) -> None:
    code, out, err = _cli(tmp_path, "make:migration", "add notes")
    assert code == 0, err
    assert (tmp_path / "migrations" / "env.py").is_file()
    _add_project_table(tmp_path)

    code, _, err = _cli(tmp_path, "migrate")
    assert code == 0, err
    tables = anyio.run(_tables, tmp_path / "var" / "ledger.db")
    assert {"nuvaryn_alembic_version", "alembic_version", "app_notes", "runs"} <= tables

    code, out, _ = _cli(tmp_path, "--json", "migrate:status")
    assert code == 0
    status = json.loads(out)
    assert status["framework"]["pending"] == []
    assert status["project"]["pending"] == []
    assert status["project"]["current"] is not None


def test_framework_only_skips_project_migrations(tmp_path: Path) -> None:
    _cli(tmp_path, "make:migration", "add notes")
    _add_project_table(tmp_path)
    code, out, err = _cli(tmp_path, "migrate", "--framework-only")
    assert code == 0, err
    code, out, _ = _cli(tmp_path, "--json", "migrate:status")
    assert code == 0
    assert len(json.loads(out)["project"]["pending"]) == 1


def test_runtime_start_refuses_pending_framework_migrations(tmp_path: Path) -> None:
    (tmp_path / "nuvaryn.toml").write_text(TOML, encoding="utf-8")
    (tmp_path / "var").mkdir()
    settings = load_settings(tmp_path, profile="dev").settings

    async def start() -> None:
        engine = ledger_engine(settings, tmp_path)
        try:
            await require_current_schema(engine)
        finally:
            await engine.dispose()

    with pytest.raises(PendingMigrations, match="nvrn migrate"):
        anyio.run(start)


def test_worker_exits_5_naming_nvrn_migrate_when_framework_migrations_are_pending(
    tmp_path: Path,
) -> None:
    (tmp_path / "var").mkdir()

    code, _, stderr = _cli(tmp_path, "worker")

    assert code == 5
    assert "nvrn migrate" in stderr


def test_dev_under_the_supervisor_exits_5_when_framework_migrations_are_pending(
    tmp_path: Path,
) -> None:
    (tmp_path / "var").mkdir()

    code, _, _ = _cli(tmp_path, "dev")  # dev.reload: the child's own exit code must come through

    assert code == 5


@pytest.fixture
async def postgres_url(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[str]:
    async with database_url(request.config, "postgres", tmp_path) as url:
        yield url


async def _pg_tables(url: str) -> set[str]:
    engine = engine_for(url)
    async with engine.connect() as conn:
        names = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    await engine.dispose()
    return names


@pytest.mark.postgres
async def test_migrate_status_and_make_migration_on_postgres(
    tmp_path: Path, postgres_url: str
) -> None:
    url = make_url(postgres_url)  # the password goes in database.password, never in the URL
    toml = TOML.replace(
        "sqlite+aiosqlite:///./var/ledger.db",
        URL.create(
            url.drivername, url.username, None, url.host, url.port, url.database
        ).render_as_string(),
    )
    env = {"NUVARYN_DATABASE__PASSWORD": url.password or ""}

    async def cli(*args: str) -> tuple[int, str, str]:  # the CLI runs its own event loop
        return await anyio.to_thread.run_sync(lambda: _cli(tmp_path, *args, toml=toml, env=env))

    code, _, err = await cli("--json", "migrate:status")
    assert code == 5, err
    code, _, err = await cli("make:migration", "add notes")
    assert code == 0, err
    _add_project_table(tmp_path)

    code, _, err = await cli("migrate")
    assert code == 0, err
    tables = await _pg_tables(postgres_url)
    assert {"nuvaryn_alembic_version", "alembic_version", "app_notes", "runs"} <= tables
    code, out, _ = await cli("--json", "migrate:status")
    assert code == 0
    status = json.loads(out)
    assert status["framework"]["pending"] == []
    assert status["project"]["pending"] == []


def test_make_migration_reuses_an_empty_revision_until_it_is_filled(tmp_path: Path) -> None:
    first = _cli(tmp_path, "make:migration", "add notes")
    again = _cli(tmp_path, "make:migration", "add notes")
    assert (again[0], again[1].splitlines()[-1]) == (0, first[1].splitlines()[-1])

    _add_project_table(tmp_path)
    code, out, err = _cli(tmp_path, "make:migration", "more")
    assert code == 0, err
    assert out.splitlines()[-1] != first[1].splitlines()[-1]
    assert len(list((tmp_path / "migrations" / "versions").glob("*.py"))) == 2


def test_make_migration_never_reuses_an_applied_revision(tmp_path: Path) -> None:
    _, first, _ = _cli(tmp_path, "make:migration", "add notes")
    assert _cli(tmp_path, "migrate")[0] == 0

    code, out, err = _cli(tmp_path, "make:migration", "more")

    assert code == 0, err
    assert out.splitlines()[-1] != first.splitlines()[-1]


def test_make_migration_warns_and_creates_when_the_ledger_is_unreachable(tmp_path: Path) -> None:
    _, first, _ = _cli(tmp_path, "make:migration", "add notes")
    toml = TOML.replace(
        "sqlite+aiosqlite:///./var/ledger.db", "postgresql+asyncpg://nobody@127.0.0.1:1/none"
    )

    code, out, err = _cli(tmp_path, "make:migration", "add notes", toml=toml)

    assert code == 0, err
    assert out.splitlines()[-1] != first.splitlines()[-1]
    assert "warning" in err
