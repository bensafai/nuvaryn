"""The runner owns its output: no upstream first-run banner, and with it no version check."""

from __future__ import annotations

from typing import Any, cast

import pydantic_ai
import pytest

from nuvaryn.agents.runner import AgentRunner
from nuvaryn.routing.guard_capability import RunSentinel
from nuvaryn.settings.models import Settings


def test_a_runner_turns_off_the_upstream_banner_and_its_version_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pydantic_ai, "BANNER_ENABLED", True)
    AgentRunner(
        {},
        {},
        sink=cast(Any, None),
        guard=RunSentinel,
        read_clients={},
        settings=Settings.model_validate({"budget": {"daily_cap_usd": "5"}}),
    )
    assert pydantic_ai.BANNER_ENABLED is False
