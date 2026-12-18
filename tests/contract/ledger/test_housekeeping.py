"""The optional approval expiry sweep marks timed-out pending approvals."""

from __future__ import annotations

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.orchestration.housekeeping import expire_approvals
from nuvaryn.settings.models import ApprovalsSettings
from nuvaryn.testing.clock import ControllableClock

from .seed import T0
from .test_approvals import ACTIONS, EXPIRY, HASH, OPERATOR, _end, _rows, _service  # pyright: ignore[reportPrivateUsage]


async def test_sweep_expires_only_pending_approvals_past_their_expiry(ledger: SqlLedger) -> None:
    old = await _end(ledger, "a", ACTIONS)
    decided = await _end(ledger, "b", ACTIONS)
    assert old.approval_id is not None
    assert decided.approval_id is not None
    await _service(ledger, ControllableClock(T0)).decide(
        decided.approval_id, "approve", HASH, OPERATOR, None
    )

    assert await expire_approvals(ledger, T0 + EXPIRY - 1, ApprovalsSettings()) == []
    assert await expire_approvals(ledger, T0 + EXPIRY, ApprovalsSettings()) == [old.approval_id]

    rows = await _rows(ledger, s.approvals)
    assert [(r["state"], r["expired_reason"]) for r in rows] == [
        ("expired", "timeout"),
        ("approved", None),
    ]
    assert (rows[0]["decider"], rows[0]["decided_at"]) == ("system", T0 + EXPIRY)
    assert rows[1]["decider"] == "cli:ben"


async def test_sweep_is_off_when_disabled(ledger: SqlLedger) -> None:
    await _end(ledger, "a", ACTIONS)

    assert await expire_approvals(ledger, T0 + EXPIRY, ApprovalsSettings(expiry_sweep=False)) == []
    [row] = await _rows(ledger, s.approvals)
    assert row["state"] == "pending"
