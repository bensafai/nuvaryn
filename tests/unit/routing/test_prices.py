"""Price book: genai-prices snapshot plus settings overrides."""

from __future__ import annotations

from decimal import Decimal

import genai_prices

from nuvaryn.routing.domain.pricing import Price
from nuvaryn.routing.prices import SnapshotPriceBook
from nuvaryn.settings.models import PriceSettings

OVERRIDE = {
    "openai": {"gpt-4o": PriceSettings(input_per_mtok=Decimal(1), output_per_mtok=Decimal(2))}
}


def test_snapshot_prices_known_models() -> None:
    assert SnapshotPriceBook({}).price("openai", "gpt-4o") == Price(Decimal("2.50"), Decimal(10))


def test_unknown_model_has_no_price() -> None:
    assert SnapshotPriceBook({}).price("openai", "no-such-model") is None


def test_compatible_endpoints_are_priced_only_by_overrides() -> None:
    book = SnapshotPriceBook(
        {
            "openai_compatible": {
                "gpt-4o": PriceSettings(input_per_mtok=Decimal(0), output_per_mtok=Decimal(0))
            }
        }
    )
    assert SnapshotPriceBook({}).price("openai_compatible", "gpt-4o") is None
    assert book.price("openai_compatible", "gpt-4o") == Price(Decimal(0), Decimal(0))


def test_overrides_win_over_the_snapshot() -> None:
    assert SnapshotPriceBook(OVERRIDE).price("openai", "gpt-4o") == Price(Decimal(1), Decimal(2))


def test_version_names_the_snapshot_and_the_overrides() -> None:
    plain, overridden = SnapshotPriceBook({}), SnapshotPriceBook(OVERRIDE)
    assert plain.version.startswith(f"genai-prices=={genai_prices.__version__}+ovr:")
    assert len(plain.version.rsplit(":", 1)[1]) == 8
    assert plain.version != overridden.version
    assert overridden.version == SnapshotPriceBook(dict(OVERRIDE)).version
