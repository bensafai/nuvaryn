"""Ledger writes that must survive a short outage: call records, run results, receipts.

Losing one is expensive. The run fails, the paid agent step runs again, or a confirmed effect is
sent again.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

import anyio

from nuvaryn.types import BudgetExceeded, LedgerConflict, StaleFencingToken

_OUTAGE_S = 45.0  # above SQLite's busy timeout, below the default lease (and writes are fenced)
_FIRST_PAUSE_S = 0.25
_log = logging.getLogger(__name__)


async def write_outcome[T](write: Callable[[], Awaitable[T]]) -> T:
    """Run WRITE, one ledger transaction, until it commits or the outage outlasts `_OUTAGE_S`.

    Shielded, so a worker shutdown waits for it. A lost claim, a conflict and a refused budget are
    answers, not outages."""
    pause_s = _FIRST_PAUSE_S
    with anyio.CancelScope(shield=True, deadline=anyio.current_time() + _OUTAGE_S) as scope:
        while True:
            try:
                return await write()
            except (StaleFencingToken, LedgerConflict, BudgetExceeded):
                raise
            except Exception:
                if anyio.current_time() + pause_s >= scope.deadline:
                    raise  # the last error, for the log of the worker slot
                _log.warning("ledger write failed, next try in %s s", pause_s, exc_info=True)
            await anyio.sleep(pause_s)
            pause_s *= 2
    raise TimeoutError(f"no answer from the ledger within {_OUTAGE_S:.0f} s")
