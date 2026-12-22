"""Work item rules: cooldown, per-day cap, follow-up need.

The ledger keeps the state and calls these rules from the dispatcher (step 5 and 6), the run end
transaction (follow-up), and the catch-up job.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from nuvaryn.types import Micros


@dataclass(frozen=True, slots=True)
class WorkItemState:
    pending_version: int = 0
    processed_version: int = 0
    last_run_started_at: Micros | None = None
    runs_day: str | None = None
    runs_today: int = 0


@dataclass(frozen=True, slots=True)
class WorkItemRules:
    cooldown_us: Micros = 300_000_000  # 0 disables (dispatch.cooldown_enabled, cooldown_s)
    daily_cap: int | None = 10  # None disables (dispatch.cap_enabled)
    coalescing: bool = True  # False: a run's input is fixed at its creation (dispatch.coalescing)


@dataclass(frozen=True, slots=True)
class Admission:
    item: WorkItemState  # with the new run counted for `today`
    not_before: Micros


def needs_run(item: WorkItemState) -> bool:
    return item.pending_version > item.processed_version


def is_capped(item: WorkItemState, today: str, rules: WorkItemRules) -> bool:
    return (
        rules.daily_cap is not None
        and item.runs_day == today
        and item.runs_today >= rules.daily_cap
    )


def admit(item: WorkItemState, today: str, now: Micros, rules: WorkItemRules) -> Admission | None:
    """A new run for an idle work item, or None when today's cap is reached.

    Cooldown counts from the previous run's start only, so later events never postpone the run.
    """
    if is_capped(item, today, rules):
        return None
    count = item.runs_today + 1 if item.runs_day == today else 1
    start = item.last_run_started_at
    not_before = now if start is None else max(now, start + rules.cooldown_us)
    return Admission(replace(item, runs_day=today, runs_today=count), not_before)
