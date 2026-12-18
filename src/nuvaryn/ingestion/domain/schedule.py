"""Latest-due tick computation for schedule triggers.

DST gaps and repeats follow cronsim's Debian cron semantics: a tick inside a gap fires right after
it, a daily tick inside a repeated hour fires once.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from cronsim import CronSim

from nuvaryn.types import Micros

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_US = timedelta(microseconds=1)


def _to_dt(t: Micros, timezone: str) -> datetime:
    return (_EPOCH + t * _US).astimezone(ZoneInfo(timezone))


def _to_us(dt: datetime) -> Micros:
    return (dt - _EPOCH) // _US


def latest_due_tick(cron: str, timezone: str, now: Micros) -> Micros:
    """The most recent tick at or before `now`. After downtime this is the one catch-up tick."""
    start = _to_dt(now, timezone).replace(microsecond=0) + timedelta(seconds=1)
    return _to_us(next(CronSim(cron, start, reverse=True)))


def next_tick(cron: str, timezone: str, now: Micros) -> Micros:
    """The first tick strictly after `now`, for the scheduler's sleep."""
    return _to_us(next(CronSim(cron, _to_dt(now, timezone))))


def delivery_id(schedule: str, tick: Micros) -> str:
    """`<schedule>:<tick UTC ISO>`: every scheduler instance derives the same identity."""
    return f"{schedule}:{(_EPOCH + tick * _US).strftime('%Y-%m-%dT%H:%M:%SZ')}"
