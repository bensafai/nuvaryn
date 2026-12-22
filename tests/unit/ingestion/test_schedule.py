"""Latest-due tick and schedule delivery identity."""

from __future__ import annotations

import zoneinfo
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from hypothesis import given
from hypothesis import strategies as st

from nuvaryn.ingestion.domain.schedule import delivery_id, latest_due_tick, next_tick

BERLIN = "Europe/Berlin"


def _us(year: int, month: int, day: int, hour: int = 0, minute: int = 0, tz: str = "UTC") -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(tz)).timestamp() * 1e6)


def test_now_exactly_at_a_tick_is_due() -> None:
    tick = _us(2026, 12, 1, 9, 0)
    assert latest_due_tick("0 9 * * *", "UTC", tick) == tick


def test_sub_second_after_a_tick_is_still_that_tick() -> None:
    tick = _us(2026, 12, 1, 9, 0)
    assert latest_due_tick("0 9 * * *", "UTC", tick + 500_000) == tick


def test_one_microsecond_before_a_tick_gives_the_previous_tick() -> None:
    assert latest_due_tick("0 9 * * *", "UTC", _us(2026, 12, 1, 9, 0) - 1) == _us(
        2026, 11, 30, 9, 0
    )


def test_after_downtime_only_the_most_recent_missed_tick_is_due() -> None:
    # Five hourly ticks missed: one catch-up for the 14:00 tick, none for 10:00-13:00.
    now = _us(2026, 12, 1, 14, 20)
    assert latest_due_tick("0 * * * *", "UTC", now) == _us(2026, 12, 1, 14, 0)


def test_delivery_identity_is_schedule_name_and_utc_tick() -> None:
    tick = _us(2026, 12, 1, 9, 0, tz=BERLIN)
    assert delivery_id("nightly", tick) == "nightly:2026-12-01T08:00:00Z"


def test_timezone_is_applied_to_the_expression() -> None:
    now = _us(2026, 12, 1, 12, 0)
    assert latest_due_tick("0 9 * * *", BERLIN, now) == _us(2026, 12, 1, 8, 0)


def test_dst_gap_fires_right_after_the_gap() -> None:
    # 2026-03-29 02:30 does not exist in Berlin. Debian cron semantics: run at 03:00 CEST.
    now = _us(2026, 3, 29, 12, 0, tz=BERLIN)
    assert latest_due_tick("30 2 * * *", BERLIN, now) == _us(2026, 3, 29, 1, 0)


def test_dst_repeat_fires_a_daily_tick_once() -> None:
    first = _us(2026, 10, 25, 0, 30)  # 02:30 CEST
    after_repeat = _us(2026, 10, 25, 1, 45)  # 02:45 CET, after the repeated hour
    assert latest_due_tick("30 2 * * *", BERLIN, after_repeat) == first


def test_month_end_last_day_and_day_31() -> None:
    now = _us(2026, 3, 15)
    assert latest_due_tick("0 0 L * *", "UTC", now) == _us(2026, 2, 28)
    assert latest_due_tick("0 0 31 * *", "UTC", now) == _us(2026, 1, 31)


def test_next_tick_is_strictly_after_now() -> None:
    tick = _us(2026, 12, 1, 9, 0)
    assert next_tick("0 9 * * *", "UTC", tick) == _us(2026, 12, 2, 9, 0)
    assert next_tick("0 9 * * *", "UTC", tick - 1) == tick


_START = _us(2026, 1, 1)
_YEAR = 366 * 86_400 * 1_000_000


@given(
    now=st.integers(_START, _START + _YEAR),
    cron=st.sampled_from(["*/15 * * * *", "0 9 * * 1-5", "30 2 * * *", "0 0 L * *"]),
    tz=st.sampled_from(["UTC", BERLIN, "America/New_York"]),
)
def test_every_now_in_a_tick_interval_maps_to_one_identity(now: int, cron: str, tz: str) -> None:
    tick = latest_due_tick(cron, tz, now)
    following = next_tick(cron, tz, tick)
    assert tick <= now < following
    # Any later scheduler pass before the next tick reproduces the same identity.
    assert latest_due_tick(cron, tz, following - 1) == tick
    assert delivery_id("s", tick).endswith("Z")
    assert datetime.fromtimestamp(tick / 1_000_000, UTC).microsecond == 0


def test_timezones_resolve_without_a_system_database() -> None:
    """Windows and slim containers have none, so the package has to bring its own."""
    zoneinfo.reset_tzpath(to=[])
    try:
        assert zoneinfo.ZoneInfo.no_cache("Europe/Berlin").key == "Europe/Berlin"
    finally:
        zoneinfo.reset_tzpath()
