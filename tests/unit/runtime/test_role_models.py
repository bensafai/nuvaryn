"""`role_models` under `models.offline`: no provider is built, `nvrn dev` runs offline."""

from typing import Any

import pytest
from pydantic_ai import Agent
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.test import TestModel

from nuvaryn.routing.metering import MeteredModel, OfflineRefusal
from nuvaryn.runtime.roles import role_models
from nuvaryn.settings import Settings

CHAIN: list[dict[str, Any]] = [
    {"provider": "openai", "model": "a"},
    {"provider": "anthropic", "model": "b"},
]


def _settings(offline: bool) -> Settings:
    return Settings.model_validate(
        {
            "budget": {"daily_cap_usd": "5"},
            "models": {"offline": offline, "roles": {"default": {"chain": CHAIN}}},
        }
    )


def test_offline_roles_use_test_models_behind_the_meter_without_keys_or_extras() -> None:
    model = role_models(_settings(offline=True), stand_in=True)["default"]

    assert isinstance(model, FallbackModel)
    metered = [m for m in model.models if isinstance(m, MeteredModel)]
    assert len(metered) == len(model.models) == 2
    assert all(isinstance(m.wrapped, TestModel) for m in metered)
    # pricing and call records still name the configured entry, not the stand-in
    assert [m.route.entry.model for m in metered] == ["a", "b"]


def test_offline_roles_outside_the_test_profile_refuse_every_request() -> None:
    model = role_models(_settings(offline=True))["default"]

    assert isinstance(model, FallbackModel)
    for metered, name in zip(model.models, ["openai:a", "anthropic:b"], strict=True):
        assert isinstance(metered, MeteredModel)
        with pytest.raises(OfflineRefusal, match=name):  # the upstream behind the meter
            Agent(metered.wrapped).run_sync("hello")
