"""Framework migration environment.

Version table `nuvaryn_alembic_version`, so a project's own `alembic_version` never collides.
"""

from __future__ import annotations

import ast
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import Script, ScriptDirectory
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import AsyncEngine

VERSION_TABLE = "nuvaryn_alembic_version"
SCRIPT_LOCATION = Path(__file__).parent


def alembic_config(url: str | None = None, script_location: Path = SCRIPT_LOCATION) -> Config:
    cfg = Config()
    # ConfigParser reads a single % as interpolation
    cfg.set_main_option("script_location", str(script_location).replace("%", "%%"))
    if url is not None:
        cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def head_revision() -> str:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    if head is None:
        raise RuntimeError("framework migrations have no head revision")
    return head


def _upgrade(conn: Connection, script_location: Path) -> None:
    cfg = alembic_config(script_location=script_location)
    cfg.attributes["connection"] = conn
    command.upgrade(cfg, "head")


async def upgrade_head(engine: AsyncEngine, script_location: Path = SCRIPT_LOCATION) -> None:
    """Upgrade one migration environment to head inside one write transaction."""
    async with engine.begin() as conn:
        await conn.run_sync(_upgrade, script_location)


def _status(
    conn: Connection, script_location: Path, version_table: str
) -> tuple[str | None, list[str]]:
    current = MigrationContext.configure(
        conn, opts={"version_table": version_table}
    ).get_current_revision()
    script = ScriptDirectory.from_config(alembic_config(script_location=script_location))
    revisions = script.iterate_revisions("heads", current)
    return current, [r.revision for r in reversed(list(revisions))]


async def revision_status(
    engine: AsyncEngine,
    script_location: Path = SCRIPT_LOCATION,
    version_table: str = VERSION_TABLE,
) -> tuple[str | None, list[str]]:
    """Current revision and the revisions not yet applied, oldest first."""
    async with engine.connect() as conn:
        return await conn.run_sync(_status, script_location, version_table)


async def pending_revisions(engine: AsyncEngine) -> list[str]:
    """Framework revisions not yet applied, oldest first."""
    return (await revision_status(engine))[1]


PROJECT_VERSION_TABLE = "alembic_version"
PROJECT_DIR = "migrations"
_PROJECT_ENV = '''"""Alembic env for this project's own schema (version table `alembic_version`).

Run through `nvrn migrate`, which passes an open connection to the ledger database.
"""

from alembic import context

connection = context.config.attributes["connection"]
context.configure(
    connection=connection,
    target_metadata=None,
    render_as_batch=connection.dialect.name == "sqlite",
)
with context.begin_transaction():
    context.run_migrations()
'''


def scaffold_project_migrations(directory: Path) -> None:
    """Create the project migration environment. Existing files are kept."""
    (directory / "versions").mkdir(parents=True, exist_ok=True)
    env = directory / "env.py"
    if not env.exists():
        env.write_text(_PROJECT_ENV, encoding="utf-8")
    mako = directory / "script.py.mako"
    if not mako.exists():
        mako.write_text((SCRIPT_LOCATION / "script.py.mako").read_text(encoding="utf-8"))


def empty_head(directory: Path) -> Script | None:
    """The project's head revision when its upgrade and downgrade are still empty."""
    if not (directory / "env.py").is_file():
        return None
    scripts = ScriptDirectory.from_config(alembic_config(script_location=directory))
    if len(heads := scripts.get_heads()) != 1:
        return None
    script = scripts.get_revision(heads[0])
    return script if _is_empty(Path(script.path)) else None


def _is_empty(path: Path) -> bool:
    bodies = {
        node.name: node.body
        for node in ast.parse(path.read_text(encoding="utf-8")).body
        if isinstance(node, ast.FunctionDef)
    }
    return all(
        isinstance(line, ast.Pass)
        or (isinstance(line, ast.Expr) and isinstance(line.value, ast.Constant))  # docstring
        for name in ("upgrade", "downgrade")
        for line in bodies.get(name, [])
    )


def make_project_revision(directory: Path, message: str) -> Path:
    """New empty project revision. Does not touch the database."""
    scaffold_project_migrations(directory)
    script = command.revision(alembic_config(script_location=directory), message=message)
    if not isinstance(script, Script):
        raise RuntimeError("alembic returned no single revision script")
    return Path(script.path)
