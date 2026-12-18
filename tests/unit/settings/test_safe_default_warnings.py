"""Disabling a safe default warns on every load, gates cannot be disabled."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import pytest

from nuvaryn.settings import SettingsError, load_settings

BASE = '[budget]\ndaily_cap_usd = "5"\n'


def test_disabled_breaker_warns_on_every_load(
    project: Callable[..., Path], caplog: pytest.LogCaptureFixture
) -> None:
    root = project(BASE + "breaker_enabled = false\n")
    with caplog.at_level(logging.WARNING, logger="nuvaryn.settings"):
        load_settings(root, env={})
        load_settings(root, env={})
    warnings = [
        r.getMessage() for r in caplog.records if "budget.breaker_enabled" in r.getMessage()
    ]
    assert len(warnings) == 2


@pytest.mark.parametrize(
    ("toml", "key"),
    [
        ("[ingestion]\nself_event_drop = false\n", "ingestion.self_event_drop"),
        ("[dispatch]\ncoalescing = false\n", "dispatch.coalescing"),
        ("[dispatch]\ncooldown_enabled = false\n", "dispatch.cooldown_enabled"),
        ("[dispatch]\ncooldown_s = 0\n", "dispatch.cooldown_s"),
        ("[dispatch]\ncap_enabled = false\n", "dispatch.cap_enabled"),
    ],
)
def test_disabling_a_dispatch_safe_default_warns(
    project: Callable[..., Path], caplog: pytest.LogCaptureFixture, toml: str, key: str
) -> None:
    with caplog.at_level(logging.WARNING, logger="nuvaryn.settings"):
        load_settings(project(BASE + toml), env={})
    assert any(key in r.getMessage() for r in caplog.records)


def test_safe_defaults_do_not_warn(
    project: Callable[..., Path], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="nuvaryn.settings"):
        load_settings(project(BASE), env={})
    assert caplog.records == []


@pytest.mark.parametrize(
    "toml",
    [
        "[approvals]\nenabled = false\n",
        "[approvals]\nrequired = false\n",
        "[tools]\nread_only = false\n",
    ],
)
def test_approval_gate_and_read_only_clients_cannot_be_disabled(
    project: Callable[..., Path], toml: str
) -> None:
    with pytest.raises(SettingsError):
        load_settings(project(BASE + toml), env={})
