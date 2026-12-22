"""Cost arithmetic in nano-USD. Every estimate rounds up."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

_NANOS_PER_TOKEN_PER_MTOK = 1000  # 1e9 nanos per USD / 1e6 tokens


@dataclass(frozen=True, slots=True)
class Price:
    """USD per million tokens. Without a cache write rate, written tokens cost the input rate."""

    input_per_mtok: Decimal
    output_per_mtok: Decimal
    cache_write_per_mtok: Decimal | None = None


class UnpricedModel(Exception):
    """No snapshot price and no fallback rate: the request is refused."""


def cost_nanos(
    price: Price, *, input_tokens: int, output_tokens: int, cache_write_tokens: int = 0
) -> int:
    """`cache_write_tokens` are part of `input_tokens`, as in pydantic-ai's usage."""
    if min(input_tokens, output_tokens, cache_write_tokens) < 0:
        raise ValueError(
            f"negative token count: {input_tokens}, {output_tokens}, {cache_write_tokens}"
        )
    usd_per_mtok = input_tokens * price.input_per_mtok + output_tokens * price.output_per_mtok
    if price.cache_write_per_mtok is not None:
        surcharge = max(price.cache_write_per_mtok - price.input_per_mtok, Decimal(0))
        usd_per_mtok += cache_write_tokens * surcharge
    nanos = usd_per_mtok * _NANOS_PER_TOKEN_PER_MTOK
    return int(nanos.to_integral_value(rounding=ROUND_CEILING))


def effective_price(
    found: Price | None, fallback: Price | None, *, provider: str, model: str
) -> tuple[Price, bool]:
    """The price to charge and whether it is an estimate."""
    if found is not None:
        return found, False
    if fallback is not None:
        return fallback, True
    raise UnpricedModel(f"no price for {provider}/{model} and no budget.fallback_price")
