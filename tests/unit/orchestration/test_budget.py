"""Budget day, reservation and settlement arithmetic."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from nuvaryn.orchestration.domain.budget import (
    budget_day,
    call_fits,
    reservation_fits,
    settle,
)


def _micros(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp() * 1_000_000)


def test_budget_day_is_the_iso_date_in_utc_by_default() -> None:
    assert budget_day(_micros("2026-12-16T23:59:59+00:00"), "UTC") == "2026-12-16"


def test_budget_day_follows_the_configured_timezone() -> None:
    now = _micros("2026-12-16T23:30:00+00:00")
    assert budget_day(now, "Europe/Berlin") == "2026-12-17"
    assert budget_day(now, "America/New_York") == "2026-12-16"


def test_budget_day_rejects_an_unknown_timezone() -> None:
    with pytest.raises(ValueError, match="Mars/Olympus"):
        budget_day(_micros("2026-12-16T00:00:00+00:00"), "Mars/Olympus")


def test_budget_day_accepts_the_epoch() -> None:
    assert budget_day(0, "UTC") == datetime(1970, 1, 1, tzinfo=UTC).date().isoformat()


@pytest.mark.parametrize(
    ("spent", "reserved", "worst", "fits"),
    [(0, 0, 100, True), (40, 50, 10, True), (40, 50, 11, False), (100, 0, 1, False)],
)
def test_reservation_fits_iff_spent_plus_reserved_plus_worst_case_within_cap(
    spent: int, reserved: int, worst: int, fits: bool
) -> None:
    assert reservation_fits(spent=spent, reserved=reserved, worst_case=worst, cap=100) is fits


def test_call_fits_counts_open_records_at_worst_case() -> None:
    # reservation 100: closed actual 30, one open at worst 50, next call worst 20 → exactly 100
    assert call_fits(closed_actual=30, open_worst=50, worst_case=20, reserved=100)
    assert not call_fits(closed_actual=30, open_worst=50, worst_case=21, reserved=100)


def test_settlement_of_a_normal_end_is_the_sum_of_actuals_and_releases_the_rest() -> None:
    s = settle(reserved=100, closed_actuals=[10, 15], open_worst_cases=[])
    assert (s.settled_nanos, s.released_nanos) == (25, 75)


def test_settlement_of_a_lost_attempt_books_open_records_at_worst_case() -> None:
    s = settle(reserved=100, closed_actuals=[10], open_worst_cases=[40, 20])
    assert (s.settled_nanos, s.released_nanos) == (70, 30)


def test_settlement_above_the_reservation_releases_nothing_and_still_books_all() -> None:
    # ceiling breach: actual cost above the worst case must still be booked
    s = settle(reserved=100, closed_actuals=[130], open_worst_cases=[])
    assert (s.settled_nanos, s.released_nanos) == (130, 0)


def test_settlement_rejects_negative_amounts() -> None:
    with pytest.raises(ValueError, match="negative"):
        settle(reserved=100, closed_actuals=[-1], open_worst_cases=[])
