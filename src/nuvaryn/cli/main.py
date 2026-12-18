"""The `nvrn` / `nuvaryn` Typer app."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any

import typer

from nuvaryn.cli import preflight
from nuvaryn.cli.errors import ExitCode, fail
from nuvaryn.settings import LoadedSettings, SettingsError, load_settings
from nuvaryn.settings.sources import SETTINGS_FILE

app = typer.Typer(add_completion=False, help="Nuvaryn: a proactive agent runtime.")


@dataclass
class CliState:
    """Global options, shared with every command through `ctx.obj`."""

    profile: str | None
    settings_file: Path
    json: bool
    _loaded: LoadedSettings | None = field(default=None, repr=False)

    @property
    def root(self) -> Path:
        return self.settings_file.parent

    def load(
        self, cli: Mapping[str, Any] | None = None, *, credentials_optional: bool = False
    ) -> LoadedSettings:
        """Settings, loaded once. Invalid settings exit 3 with every issue.

        CLI: values of settings-mapped command flags, the highest settings layer.
        Given, they reload past the root callback's preflight load and replace the cache.
        credentials_optional: see `load_settings`.
        """
        if self._loaded is None or cli:
            try:
                self._loaded = load_settings(
                    self.root,
                    cli=cli,
                    profile=self.profile,
                    settings_file=self.settings_file,
                    credentials_optional=credentials_optional,
                )
            except SettingsError as exc:
                fail(ExitCode.SETTINGS_INVALID, str(exc))
            # contract paths are relative to the project; a console script does not add it
            root = str(self.root.resolve())
            if root not in sys.path:
                sys.path.insert(0, root)
        return self._loaded


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"nuvaryn {version('nuvaryn')}")
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    profile: Annotated[
        str | None, typer.Option("--profile", help="Overrides NUVARYN_PROFILE.")
    ] = None,
    settings: Annotated[Path, typer.Option("--settings", help="Path of the settings file.")] = Path(
        SETTINGS_FILE
    ),
    json: Annotated[bool, typer.Option("--json", help="Print data as JSON.")] = False,
    _version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_print_version, is_eager=True, help="Print the version."
        ),
    ] = False,
) -> None:
    state = CliState(profile, settings, json)
    ctx.obj = state
    try:
        preflight.check_python()
        # init creates the settings: it never reads an existing project's.
        # doctor reports missing extras and keys as fail rows itself.
        if ctx.invoked_subcommand in ("init", "doctor"):
            pass
        elif settings.is_file():
            preflight.check_extras(state.load().settings)
        else:
            # env-only settings still name extras; invalid ones are the command's to report
            try:
                env_only = load_settings(state.root, profile=profile, settings_file=settings)
            except SettingsError:
                env_only = None
            if env_only is not None:
                preflight.check_extras(env_only.settings)
    except preflight.PreflightError as exc:
        fail(ExitCode.MISSING_EXTRA, str(exc))
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())


def _register() -> None:
    # Imported here: command modules import CliState from this module.
    from nuvaryn.cli.commands import (
        agents,
        approvals,
        config,
        dev,
        dispatch,
        doctor,
        executions,
        init,
        ledger,
        make_agent,
        migrate,
        runs,
        runtime,
        simulate,
    )

    app.command("init")(init.init)
    app.command("config:show")(config.show)
    app.command("doctor")(doctor.doctor)
    app.command("migrate")(migrate.migrate)
    app.command("migrate:status")(migrate.migrate_status)
    app.command("make:migration")(migrate.make_migration)
    app.command("dev")(dev.dev)
    app.command("serve")(runtime.serve)
    app.command("worker")(runtime.worker)
    app.command("scheduler")(runtime.scheduler)
    app.command("dispatch")(dispatch.dispatch)
    app.command("agents:check")(agents.check)
    app.command("make:agent")(make_agent.make_agent)
    app.command("simulate")(simulate.simulate)
    app.command("ledger:prune")(ledger.prune)
    app.add_typer(approvals.app, name="approvals")
    app.add_typer(executions.app, name="executions")
    app.add_typer(runs.app, name="runs")


_register()
