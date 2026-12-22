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


def test_the_cache_write_rate_is_the_highest_of_the_snapshot_and_only_set_above_input() -> None:
    book = SnapshotPriceBook({})
    opus = book.price("anthropic", "claude-opus-4-5")
    assert opus is not None
    assert (opus.input_per_mtok, opus.cache_write_per_mtok) == (Decimal(5), Decimal(10))  # 1 h
    gpt = book.price("openai", "gpt-5.6-cyber")
    assert gpt is not None
    assert gpt.cache_write_per_mtok == Decimal("15.625")


def test_an_override_can_set_the_cache_write_rate() -> None:
    plain = PriceSettings(input_per_mtok=Decimal(1), output_per_mtok=Decimal(2))
    cached = plain.model_copy(update={"cache_write_per_mtok": Decimal(3)})
    book = SnapshotPriceBook({"openai": {"m": cached}})
    assert book.price("openai", "m") == Price(Decimal(1), Decimal(2), Decimal(3))
    assert book.version != SnapshotPriceBook({"openai": {"m": plain}}).version
