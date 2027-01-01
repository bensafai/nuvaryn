"""Extreme expiry, attempt and backoff values are refused at startup, not when they are used."""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from nuvaryn.governance.domain.execution_policy import backoff_s
from nuvaryn.settings.models import ApprovalsSettings, ExecutorSettings


@pytest.mark.parametrize(
    ("section", "key", "highest"),
    [
        (ApprovalsSettings, "expiry_h", 8_760),
        (ExecutorSettings, "max_attempts", 100),
        (ExecutorSettings, "backoff_base_s", 86_400),
        (ExecutorSettings, "backoff_cap_s", 86_400),
    ],
)
def test_values_beyond_the_highest_are_refused(
    section: type[ApprovalsSettings] | type[ExecutorSettings], key: str, highest: int
) -> None:
    assert getattr(section.model_validate({key: highest}), key) == highest
    for value in (0, highest + 1, math.inf):
        with pytest.raises(ValidationError):
            section.model_validate({key: value})


def test_the_backoff_of_the_last_allowed_attempt_is_finite() -> None:
    assert backoff_s(100, base=86_400.0, cap=86_400.0) == 86_400
