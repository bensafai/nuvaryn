from decimal import Decimal

import pytest

from nuvaryn.types import LedgerConflict, usd_to_nanos


def test_usd_to_nanos_rounds_up() -> None:
    assert usd_to_nanos(Decimal("5.00")) == 5_000_000_000
    assert usd_to_nanos(Decimal("0.0000000001")) == 1
    assert usd_to_nanos("0.000000001") == 1


def test_usd_to_nanos_rejects_non_finite() -> None:
    with pytest.raises(ValueError, match="finite"):
        usd_to_nanos(Decimal("NaN"))


def test_ledger_conflict_carries_reason() -> None:
    assert LedgerConflict("expired").reason == "expired"
