"""Output-token ceiling selection per provider."""

from __future__ import annotations

import pytest

from nuvaryn.routing.domain.ceilings import (
    CeilingUnenforceable,
    OutputBudgetExhausted,
    select_ceiling,
)


def _select(
    provider: str = "anthropic",
    *,
    entry: int | None = 4096,
    requested: int | None = None,
    remaining: int | None = 10_000,
    reasoning: bool = False,
    ceiling_enforced: bool = False,
) -> int:
    return select_ceiling(
        provider=provider,
        model="m",
        entry_ceiling=entry,
        requested=requested,
        remaining=remaining,
        reasoning=reasoning,
        ceiling_enforced=ceiling_enforced,
    )


def test_ceiling_is_the_smallest_known_limit() -> None:
    assert _select(entry=4096, requested=8000, remaining=10_000) == 4096
    assert _select(entry=4096, requested=1000, remaining=10_000) == 1000
    assert _select(entry=4096, requested=None, remaining=300) == 300


@pytest.mark.parametrize("provider", ["anthropic", "openai", "google"])
def test_reasoning_is_allowed_where_the_ceiling_bills_thinking_tokens(provider: str) -> None:
    assert _select(provider, reasoning=True) == 4096


def test_reasoning_on_a_compatible_endpoint_without_attestation_is_refused() -> None:
    with pytest.raises(CeilingUnenforceable, match="openai_compatible:m"):
        _select("openai_compatible", reasoning=True)


def test_reasoning_on_an_attested_compatible_endpoint_is_allowed() -> None:
    assert _select("openai_compatible", reasoning=True, ceiling_enforced=True) == 4096


def test_plain_requests_on_a_compatible_endpoint_are_allowed() -> None:
    assert _select("openai_compatible") == 4096


def test_a_request_without_any_limit_is_refused() -> None:
    with pytest.raises(CeilingUnenforceable, match="no output-token ceiling"):
        _select(entry=None, requested=None, remaining=None)


def test_an_exhausted_output_budget_stops_the_request() -> None:
    with pytest.raises(OutputBudgetExhausted):
        _select(remaining=0)
