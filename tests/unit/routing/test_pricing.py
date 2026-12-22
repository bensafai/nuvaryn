"""Cost arithmetic in nano-USD."""

from __future__ import annotations

from decimal import Decimal

import pytest

from nuvaryn.routing.domain.pricing import Price, UnpricedModel, cost_nanos, effective_price

SONNET_LIKE = Price(input_per_mtok=Decimal(3), output_per_mtok=Decimal(15))
FALLBACK = Price(input_per_mtok=Decimal(10), output_per_mtok=Decimal(30))


def test_cost_is_tokens_times_price_per_million() -> None:
    # 1000 x $3/M + 500 x $15/M = $0.003 + $0.0075
    assert cost_nanos(SONNET_LIKE, input_tokens=1000, output_tokens=500) == 10_500_000


def test_fractions_of_a_nano_round_up() -> None:
    tiny = Price(input_per_mtok=Decimal("0.0000001"), output_per_mtok=Decimal(0))
    assert cost_nanos(tiny, input_tokens=1, output_tokens=0) == 1


def test_zero_tokens_cost_nothing() -> None:
    assert cost_nanos(SONNET_LIKE, input_tokens=0, output_tokens=0) == 0


def test_negative_token_counts_are_rejected() -> None:
    with pytest.raises(ValueError, match="negative"):
        cost_nanos(SONNET_LIKE, input_tokens=-1, output_tokens=0)


def test_known_price_is_not_estimated() -> None:
    assert effective_price(SONNET_LIKE, FALLBACK, provider="p", model="m") == (SONNET_LIKE, False)


def test_unknown_model_uses_the_fallback_rate_and_is_estimated() -> None:
    assert effective_price(None, FALLBACK, provider="p", model="m") == (FALLBACK, True)


def test_unknown_model_without_fallback_is_refused() -> None:
    with pytest.raises(UnpricedModel, match="p/m"):
        effective_price(None, None, provider="p", model="m")


def test_cache_writes_cost_their_own_rate_and_are_part_of_the_input() -> None:
    price = Price(Decimal(4), Decimal(20), cache_write_per_mtok=Decimal(5))
    # 600 x $4/M + 400 x $5/M
    assert (
        cost_nanos(price, input_tokens=1000, output_tokens=0, cache_write_tokens=400) == 4_400_000
    )
    # a price without a write rate charges written tokens as input
    assert (
        cost_nanos(SONNET_LIKE, input_tokens=10, output_tokens=0, cache_write_tokens=10) == 30_000
    )
