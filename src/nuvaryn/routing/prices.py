"""Price book from the bundled genai-prices snapshot plus settings overrides.

The snapshot is never refreshed over the network, so costs stay reproducible.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from decimal import Decimal

import genai_prices

from nuvaryn.routing.domain.pricing import Price
from nuvaryn.settings.models import PriceSettings

_MTOK = 1_000_000
# An OpenAI-compatible endpoint can serve any model at any price: only overrides apply.
_SNAPSHOT_PROVIDERS = {"openai", "anthropic", "google"}


def price_of(p: PriceSettings) -> Price:
    return Price(p.input_per_mtok, p.output_per_mtok, p.cache_write_per_mtok)


class SnapshotPriceBook:
    def __init__(self, overrides: Mapping[str, Mapping[str, PriceSettings]]) -> None:
        self._overrides = {
            provider: {model: price_of(p) for model, p in models.items()}
            for provider, models in overrides.items()
        }
        canonical = json.dumps(
            {
                provider: {
                    m: [
                        str(rate)
                        for rate in (p.input_per_mtok, p.output_per_mtok, p.cache_write_per_mtok)
                        if rate is not None
                    ]
                    for m, p in models.items()
                }
                for provider, models in self._overrides.items()
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(canonical.encode()).hexdigest()[:8]
        self.version = f"genai-prices=={genai_prices.__version__}+ovr:{digest}"

    def price(self, provider: str, model: str) -> Price | None:
        if (override := self._overrides.get(provider, {}).get(model)) is not None:
            return override
        if provider not in _SNAPSHOT_PROVIDERS:
            return None
        # shortcut: priced at one million tokens, which selects the highest context tier, and every
        # cache write at the longest retention; upgrade to per-usage pricing if actuals must match
        # bills.
        plain = {"input_tokens": _MTOK, "output_tokens": _MTOK}
        written = plain | {"cache_write_tokens": _MTOK}
        try:
            calc, *writes = (
                genai_prices.calc_price(genai_prices.Usage(**u), model, provider_id=provider)
                for u in (plain, written, written | {"cache_write_1h_tokens": _MTOK})
            )
        except LookupError:
            return None
        rate = Decimal(calc.input_price)
        write_rate = max(Decimal(w.input_price) for w in writes)
        return Price(rate, Decimal(calc.output_price), write_rate if write_rate > rate else None)
