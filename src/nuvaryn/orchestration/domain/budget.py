"""Budget day, reservation and settlement arithmetic.

The SQL adapter enforces the same inequalities in its conditional writes, these functions are the
single readable statement of them and what the run loop uses for decisions outside a transaction.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def budget_day(now: int, timezone: str) -> str:
    """ISO date of `now` (UTC epoch microseconds) in the budget timezone."""
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown budget timezone: {timezone}") from exc
    return datetime.fromtimestamp(now / 1_000_000, UTC).astimezone(zone).date().isoformat()


def reservation_fits(*, spent: int, reserved: int, worst_case: int, cap: int) -> bool:
    return spent + reserved + worst_case <= cap


def call_fits(*, closed_actual: int, open_worst: int, worst_case: int, reserved: int) -> bool:
    """A call record may open only while the attempt stays inside its reservation."""
    return closed_actual + open_worst + worst_case <= reserved


@dataclass(frozen=True, slots=True)
class Settlement:
    settled_nanos: int  # moved to spent
    released_nanos: int  # returned to the day's headroom beyond what was spent


def settle(
    *, reserved: int, closed_actuals: Iterable[int], open_worst_cases: Iterable[int]
) -> Settlement:
    """Actuals of closed records plus the worst case of open ones."""
    amounts = [*closed_actuals, *open_worst_cases]
    if reserved < 0 or any(a < 0 for a in amounts):
        raise ValueError("negative amount in settlement")
    settled = sum(amounts)
    return Settlement(settled_nanos=settled, released_nanos=max(reserved - settled, 0))
