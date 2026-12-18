"""A webhook source without a bot identity warns, and is refused under prod."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import pytest

from nuvaryn.settings import SettingsError, load_settings

BASE = '[budget]\ndaily_cap_usd = "5"\n'
SECRET_ENV = {"NUVARYN_INGESTION__SOURCES__GITHUB__MAIN__SECRETS": '["s"]'}
KEY = "ingestion.bot_identities.github:main"


def test_a_source_without_bot_identity_warns(
    project: Callable[..., Path], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="nuvaryn.settings"):
        load_settings(project(BASE), env=SECRET_ENV)
    assert any(KEY in r.getMessage() for r in caplog.records)


def test_a_source_without_bot_identity_is_refused_under_prod(
    project: Callable[..., Path],
) -> None:
    with pytest.raises(SettingsError) as exc:
        load_settings(project(BASE), env=SECRET_ENV, profile="prod")
    assert [(i.key, i.source) for i in exc.value.issues] == [(KEY, "missing")]


@pytest.mark.parametrize("profile", ["dev", "prod"])
def test_a_source_with_bot_identity_neither_warns_nor_fails(
    project: Callable[..., Path], caplog: pytest.LogCaptureFixture, profile: str
) -> None:
    toml = BASE + '[ingestion.bot_identities]\n"github:main" = ["nuvaryn-bot"]\n'
    with caplog.at_level(logging.WARNING, logger="nuvaryn.settings"):
        load_settings(project(toml), env=SECRET_ENV, profile=profile)
    assert caplog.records == []
