"""The CLI decider without an OS user name, as in a container with an arbitrary UID."""

from __future__ import annotations

import getpass

import pytest
import typer

# registers the commands, which import each other
from nuvaryn.cli import main  # noqa: F401  # pyright: ignore[reportUnusedImport]
from nuvaryn.cli.commands.approvals import decider
from nuvaryn.cli.errors import ExitCode
from nuvaryn.settings import Settings


@pytest.mark.parametrize("error", [OSError, ImportError, KeyError])
def test_without_an_os_user_settings_load_but_a_decision_needs_a_configured_name(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def no_user() -> str:
        raise error("no user")

    monkeypatch.setattr(getpass, "getuser", no_user)
    base = {"budget": {"daily_cap_usd": "1"}}

    settings = Settings.model_validate(base | {"cli": {}})
    with pytest.raises(typer.Exit) as exc:
        decider(settings)
    assert exc.value.exit_code == ExitCode.SETTINGS_INVALID

    named = Settings.model_validate(base | {"cli": {"operator_identity": "ops"}})
    assert decider(named).name == "ops"
