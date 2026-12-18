"""Periodic housekeeping jobs over the ledger."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from nuvaryn.orchestration.ports import HousekeepingLedger, PruneCounts
from nuvaryn.settings.models import ApprovalsSettings
from nuvaryn.types import Micros

log = logging.getLogger(__name__)


async def expire_approvals(
    ledger: HousekeepingLedger, now: Micros, settings: ApprovalsSettings
) -> Sequence[int]:
    """Marks pending approvals past their expiry as expired (timeout). Display only: the decision
    guard already refuses them. Returns the expired ids."""
    if not settings.expiry_sweep:
        return []
    async with ledger.transaction() as session:
        expired = await session.expire_pending_approvals(now)
    for approval_id in expired:
        log.info("approval expired approval_id=%s reason=timeout", approval_id)
    return expired


async def catch_up(ledger: HousekeepingLedger, limit: int = 100) -> Sequence[int]:
    """Queue one run for every idle work item with pending input the cap now admits, typically
    at the start of a budget day. Safe to run on every pass. Returns the new run ids."""
    async with ledger.transaction() as session:
        created = await session.catch_up_runs(limit)
    for run_id in created:
        log.info("catch-up run queued run_id=%s", run_id)
    return created


async def prune(
    ledger: HousekeepingLedger, now: Micros, days: int, *, dry_run: bool = False
) -> PruneCounts:
    """Clears event payloads, transcripts and plan content past retention. The same
    statements back `nvrn ledger:prune`. Safe to run on every pass."""
    async with ledger.transaction() as session:
        counts = await session.prune_content(now, days, dry_run=dry_run)
    if counts != PruneCounts() and not dry_run:
        log.info(
            "retention pruned events=%s transcripts=%s plans=%s",
            counts.events,
            counts.transcripts,
            counts.plans,
        )
    return counts
