"""Worst-case cost of one request and its conservative input bound."""

from __future__ import annotations

from collections.abc import Iterable

from nuvaryn.routing.domain.pricing import Price, cost_nanos


def utf8_input_bound(texts: Iterable[str], blobs: Iterable[bytes]) -> int:
    """UTF-8 byte length, which is at least the token count of any byte-level BPE tokenizer."""
    return sum(len(t.encode("utf-8")) for t in texts) + sum(len(b) for b in blobs)


def worst_case_nanos(price: Price, *, input_bound: int, output_ceiling: int) -> int:
    return cost_nanos(price, input_tokens=input_bound, output_tokens=output_ceiling)
