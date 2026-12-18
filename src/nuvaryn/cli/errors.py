"""CLI exit codes and the one way to fail with a message."""

from __future__ import annotations

from enum import IntEnum
from typing import NoReturn

import typer


class ExitCode(IntEnum):
    OK = 0
    FAILED = 1
    USAGE = 2
    SETTINGS_INVALID = 3
    MISSING_EXTRA = 4
    PENDING_MIGRATIONS = 5
    CONFLICT = 6
    NOT_FOUND = 7


def fail(code: ExitCode, message: str) -> NoReturn:
    """Diagnostics go to stderr, data to stdout."""
    typer.echo(message, err=True)
    raise typer.Exit(int(code))
