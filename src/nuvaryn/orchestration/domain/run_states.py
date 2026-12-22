"""Run transitions and failure reasons of spec "State Machines".

Pure functions: the SQL adapter performs the same transitions as guarded writes, the run loop
uses these to decide which write to issue.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

type RunState = Literal[
    "queued", "budget_blocked", "running", "proposed", "completed_noop", "failed", "failed_limit"
]
type EndState = Literal["proposed", "completed_noop", "failed", "failed_limit"]

ACTIVE: frozenset[RunState] = frozenset({"queued", "budget_blocked", "running"})
TERMINAL: frozenset[RunState] = frozenset({"proposed", "completed_noop", "failed", "failed_limit"})

ATTEMPTS_EXHAUSTED = "attempts_exhausted"
OUTPUT_VALIDATION = "output_validation"
CEILING_UNENFORCEABLE = "ceiling_unenforceable"
METERING_REFUSED = "metering_refused"
UNHANDLED_ERROR = "unhandled_error"
AGENT_NOT_ENABLED = "agent_not_enabled"
WORST_CASE_OVER_CAP = "worst_case_exceeds_daily_cap"


def usage_limit_reason(limit: str) -> str:
    return f"usage_limit:{limit}"


class IllegalTransition(Exception):
    pass


@dataclass(frozen=True, slots=True)
class RunSnapshot:
    state: RunState
    attempt_count: int
    max_attempts: int
    fencing_token: int
    failure_reason: str | None = None


def new_run(*, max_attempts: int) -> RunSnapshot:
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    return RunSnapshot("queued", attempt_count=0, max_attempts=max_attempts, fencing_token=0)


def claim(run: RunSnapshot, *, reserved: bool) -> RunSnapshot:
    """queued|budget_blocked → running when the reservation succeeded, else budget_blocked."""
    if run.state not in ("queued", "budget_blocked"):
        raise IllegalTransition(f"cannot claim a run in state {run.state}")
    if not reserved:
        return replace(run, state="budget_blocked")
    if run.attempt_count >= run.max_attempts:
        raise IllegalTransition("no attempts left")
    return replace(
        run,
        state="running",
        attempt_count=run.attempt_count + 1,
        fencing_token=run.fencing_token + 1,
    )


def refuse(run: RunSnapshot) -> RunSnapshot:
    """queued|budget_blocked → failed_limit: the worst case is above the whole daily cap, so no
    budget day can admit the run, and waiting would block every run behind it."""
    if run.state not in ("queued", "budget_blocked"):
        raise IllegalTransition(f"cannot refuse a run in state {run.state}")
    return replace(run, state="failed_limit", failure_reason=WORST_CASE_OVER_CAP)


def end(run: RunSnapshot, to: EndState, reason: str | None) -> RunSnapshot:
    if run.state != "running":
        raise IllegalTransition(f"cannot end a run in state {run.state}")
    if (reason is not None) is not (to in ("failed", "failed_limit")):
        raise IllegalTransition(f"state {to} with reason {reason!r}: reason iff failed")
    return replace(run, state=to, failure_reason=reason)


def lose_attempt(run: RunSnapshot) -> RunSnapshot:
    """Crash, lease expiry or shutdown release: retry while attempts remain."""
    if run.state != "running":
        raise IllegalTransition(f"cannot lose an attempt of a run in state {run.state}")
    if run.attempt_count < run.max_attempts:
        return replace(run, state="queued")
    return replace(run, state="failed", failure_reason=ATTEMPTS_EXHAUSTED)
