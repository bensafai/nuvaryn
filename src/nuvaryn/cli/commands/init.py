"""`nvrn init [NAME]`.

Prompts for every choice not given as a flag, unless `--no-input`, so both modes render the same
templates from the same values.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from importlib.metadata import distribution, version
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlparse
from urllib.request import url2pathname  # pyright: ignore[reportDeprecated]  # see uv_source

import typer

from nuvaryn.adapters.ledger.migrations import PROJECT_DIR, scaffold_project_migrations
from nuvaryn.cli.errors import ExitCode, fail
from nuvaryn.cli.generators.scaffold import render, scaffold

# The server password never goes into the URL (settings validation), it comes from the env.
DATABASES = {
    "sqlite": "sqlite+aiosqlite:///./var/ledger.db",
    "postgres": "postgresql+asyncpg://nuvaryn@localhost:5432/nuvaryn",
}
DATABASE_ENV = (
    "# Password of the PostgreSQL user in database.url.\n"
    "NUVARYN_DATABASE__PASSWORD=<your database password>\n"
)
# Provider -> package extra. openai_compatible servers (vLLM, Ollama, ...) speak the OpenAI API.
PROVIDERS = {
    "openai": "openai",
    "anthropic": "anthropic",
    "google": "google",
    "openai_compatible": "openai",
}
COMPATIBLE_URL = "http://localhost:11434/v1"
# Contract bindings of the hello agent. Manual stays bound so `nvrn dispatch hello` always works.
BINDINGS = {
    "manual": '{"kind": "manual"}',
    "github": '{"kind": "webhook", "source": "github", "event_types": ["issues.opened"]}',
    "schedule": '{"kind": "schedule", "name": "daily", "cron": "0 9 * * *"}',
}
TRIGGERS = tuple(BINDINGS)
# The instance name holds a dot, which an env var name cannot: the whole source table is JSON.
GITHUB_ENV = (
    "# Webhook secret of the github.com instance (one, or two while rotating).\n"
    'NUVARYN_INGESTION__SOURCES__GITHUB={"github.com": {"secrets": ["<your webhook secret>"]}}\n'
    "# Login of the bot account: its own events are dropped, required under prod.\n"
    'NUVARYN_INGESTION__BOT_IDENTITIES={"github:github.com": ["<your bot login>"]}\n'
)
EXAMPLES = ("github-triage",)
# Created by tools or by `nvrn migrate`, never by the templates, so never a conflict.
IGNORED = {".git", ".venv", "var", "uv.lock", ".env", PROJECT_DIR, "__pycache__", ".pytest_cache"}


def uv_source(direct_url: str | None) -> str:
    """The [tool.uv.sources] block for a nuvaryn installed from a local directory, else "".

    Before a release the pinned version exists only in a checkout, so a project generated from one
    must resolve nuvaryn there. `direct_url` is the PEP 610 record, absent for index installs.
    """
    record: dict[str, Any] = json.loads(direct_url) if direct_url else {}
    if "dir_info" not in record:
        return ""
    # A JSON string is a valid TOML basic string, so json.dumps quotes and escapes the path.
    # On Windows type stubs resolve url2pathname to the deprecated nturl2path. The public
    # urllib function is not deprecated, and Path.from_uri needs Python 3.13.
    local = url2pathname(urlparse(str(record["url"])).path)  # pyright: ignore[reportDeprecated]
    path = json.dumps(local)
    editable = str(bool(record["dir_info"].get("editable"))).lower()
    return f"\n[tool.uv.sources]\nnuvaryn = {{ path = {path}, editable = {editable} }}\n"


def lock(root: Path) -> None:
    """Write uv.lock. Without uv the project still runs on this Python, so only a note.

    A failed `uv lock` fails init: the manifest does not resolve, so `uv run` cannot start it.
    """
    missing = f"uv.lock is missing: create it with `cd {root} && uv lock`"
    uv = shutil.which("uv")
    if uv is None:
        typer.echo(f"uv not found, {missing}", err=True)
        return
    # Fixed argv, the executable resolved from PATH like a shell would.
    done = subprocess.run(  # noqa: S603
        [uv, "lock"], cwd=root, check=False, capture_output=True, text=True
    )
    if done.returncode != 0:
        fail(ExitCode.FAILED, f"`uv lock` failed, {missing}\n{done.stderr}")


def _choose(
    values: list[str] | None, label: str, options: tuple[str, ...], no_input: bool, *, many: bool
) -> list[str]:
    """The flag values, else the default without input, else a prompt (comma-separated if many)."""
    if not values:
        if no_input:
            values = [options[0]]
        else:
            hint = f"{label} (comma-separated)" if many else label
            answer = str(typer.prompt(hint, default=options[0]))
            values = [v.strip() for v in answer.split(",")] if many else [answer]
    for value in values:
        if value not in options:
            fail(ExitCode.USAGE, f"{label} {value!r} is not one of {', '.join(options)}")
    return values


def _conflicts(root: Path, rendered: dict[str, str]) -> list[str]:
    """Files in root that are not an identical rendered file."""
    if not root.exists():
        return []
    found: list[str] = []
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if not path.is_file() or IGNORED & set(relative.parts):
            continue
        name = relative.as_posix()
        if rendered.get(name) != path.read_text(encoding="utf-8", errors="replace"):
            found.append(name)
    return sorted(found)


def init(
    name: Annotated[str | None, typer.Argument(help="Project directory.")] = None,
    db: Annotated[str | None, typer.Option("--db")] = None,
    provider: Annotated[list[str] | None, typer.Option("--provider")] = None,
    trigger: Annotated[list[str] | None, typer.Option("--trigger")] = None,
    force: Annotated[bool, typer.Option("--force", help="Overwrite conflicting files.")] = False,
    no_input: Annotated[bool, typer.Option("--no-input", help="Never prompt.")] = False,
    example: Annotated[
        str | None, typer.Option("--example", help="Add a reference app: github-triage.")
    ] = None,
) -> None:
    """Create a project with a hello-world agent and a passing offline test."""
    if name is None:
        name = "." if no_input else str(typer.prompt("Project directory", default="."))
    root = (Path.cwd() / name).resolve()
    if example is not None and example not in EXAMPLES:
        fail(ExitCode.USAGE, f"example {example!r} is not one of {', '.join(EXAMPLES)}")
    database = _choose([db] if db else None, "Database", tuple(DATABASES), no_input, many=False)[0]
    providers = _choose(provider, "Provider", tuple(PROVIDERS), no_input, many=True)
    chosen = set(_choose(trigger, "Trigger", TRIGGERS, no_input, many=True))
    bound = [t for t in TRIGGERS if t == "manual" or t in chosen]
    first = providers[0]
    base_url = f', base_url = "{COMPATIBLE_URL}"' if first == "openai_compatible" else ""
    keys = [p for p in dict.fromkeys(providers) if p != "openai_compatible"]  # keyless servers
    extras = [PROVIDERS[p] for p in providers] + (["postgres"] if database == "postgres" else [])
    values = {
        "name": root.name,
        "database_url": DATABASES[database],
        "chain_entry": f'{{ provider = "{first}", model = "<set me>"{base_url} }}',
        "extras": ",".join(dict.fromkeys(extras)),
        "provider_env": "".join(
            f"NUVARYN_PROVIDERS__{p.upper()}__API_KEY=<your {p} API key>\n" for p in keys
        ),
        "database_env": DATABASE_ENV if database == "postgres" else "",
        "nuvaryn_version": version("nuvaryn"),
        "nuvaryn_source": uv_source(distribution("nuvaryn").read_text("direct_url.json")),
        "triggers": f"[{', '.join(BINDINGS[t] for t in bound)}]",
        "trigger_env": GITHUB_ENV if "github" in bound else "",
    }
    templates = ["project", *(f"trigger-{t}" for t in bound if t != "manual")]
    if example is not None:  # rendered last: its nuvaryn.toml and .env.example replace the base
        templates.append(f"example-{example}")
    rendered = {k: v for template in templates for k, v in render(template, values).items()}
    conflicts = _conflicts(root, rendered)
    if conflicts and not force:
        listing = "\n".join(f"  {c}" for c in conflicts)
        fail(ExitCode.CONFLICT, f"{root} is not empty, conflicting files:\n{listing}\nuse --force")
    results = [scaffold(template, root, values, force=True) for template in templates]
    scaffold_project_migrations(root / PROJECT_DIR)
    for result in results:
        for label, paths in (("created", result.created), ("overwritten", result.overwritten)):
            for path in paths:
                typer.echo(f"{label} {path}")
    if not (root / "uv.lock").exists():
        lock(root)  # after the listing, so a failure is the last thing printed
    typer.echo(f"next: cd {name} && uv run pytest", err=True)
