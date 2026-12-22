"""Worst-case cost and the conservative input bound."""

from __future__ import annotations

from decimal import Decimal

from nuvaryn.routing.domain.pricing import Price, cost_nanos
from nuvaryn.routing.domain.worst_case import utf8_input_bound, worst_case_nanos

PRICE = Price(input_per_mtok=Decimal(3), output_per_mtok=Decimal(15))


def test_worst_case_is_input_bound_plus_output_ceiling_at_snapshot_prices() -> None:
    assert worst_case_nanos(PRICE, input_bound=2000, output_ceiling=1024) == cost_nanos(
        PRICE, input_tokens=2000, output_tokens=1024
    )


def test_input_bound_counts_utf8_bytes_of_every_part() -> None:
    # "ä" is two UTF-8 bytes; a byte-level BPE token covers at least one byte
    assert utf8_input_bound(["abc", "ä"], [b"{}"]) == 3 + 2 + 2


def test_empty_request_has_a_zero_bound() -> None:
    assert utf8_input_bound([], []) == 0


def test_a_request_that_may_write_the_cache_is_bounded_at_the_write_rate() -> None:
    price = Price(Decimal(4), Decimal(20), cache_write_per_mtok=Decimal(5))
    assert worst_case_nanos(price, input_bound=100, output_ceiling=0, cache_writes=True) == 500_000
    assert worst_case_nanos(price, input_bound=100, output_ceiling=0) == 400_000
