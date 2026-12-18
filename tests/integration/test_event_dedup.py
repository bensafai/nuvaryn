"""0 duplicate trigger events across 1,000 redelivered webhooks and 1,000 schedule ticks
processed by two scheduler instances.

Each webhook goes out twice at once with the same delivery ID, and both schedulers tick on the
same clock at once, so every duplicate races its original into the inbox.
"""

from __future__ import annotations

from pathlib import Path

import anyio
import httpx
import pytest
from sqlalchemy import func, select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlEventInbox, SqlLedger
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.agents.contract import ScheduleTrigger
from nuvaryn.api.app import create_app
from nuvaryn.ingestion.scheduler import Scheduler
from nuvaryn.settings.models import Settings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.webhooks import signed_webhook_request

pytestmark = pytest.mark.event_dedup

N = 1000
SETTINGS = Settings.model_validate(
    {
        "budget": {"daily_cap_usd": "1"},
        "ingestion": {"sources": {"github": {"github.com": {"secrets": ["s3cret"]}}}},
    }
)
EVERY_MINUTE = ScheduleTrigger(kind="schedule", name="minutely", cron="* * * * *")


def _payload(n: int) -> dict[str, object]:
    return {
        "action": "opened",
        "sender": {"login": "octocat"},
        "repository": {"name": "r", "owner": {"login": "o"}},
        "issue": {"number": n},
    }


async def test_redeliveries_and_two_schedulers_store_no_duplicate_events(tmp_path: Path) -> None:
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{tmp_path / 'ledger.db'}")
    await upgrade_head(engine)
    clock = ControllableClock()
    ledger = SqlLedger(engine, clock)
    statuses: list[int] = []

    async def deliver_twice(client: httpx.AsyncClient, n: int) -> None:
        request = signed_webhook_request(
            SETTINGS.ingestion, "github", "issues", _payload(n), delivery=f"d-{n}"
        )

        async def post() -> None:
            statuses.append((await client.post(**request)).status_code)

        async with anyio.create_task_group() as tg:
            tg.start_soon(post)
            tg.start_soon(post)

    schedulers = [Scheduler(SqlEventInbox(ledger, clock), [EVERY_MINUTE], clock) for _ in "ab"]
    try:
        transport = httpx.ASGITransport(app=create_app(SETTINGS, ledger, clock))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for n in range(N):
                await deliver_twice(client, n)
        for _ in range(N):
            await clock.advance(60)
            async with anyio.create_task_group() as tg:
                for scheduler in schedulers:
                    tg.start_soon(scheduler.tick_once)

        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(s.trigger_events.c.source, func.count()).group_by(
                        s.trigger_events.c.source
                    )
                )
            ).all()
    finally:
        await engine.dispose()

    assert set(statuses) <= {200, 202}, set(statuses)
    assert dict(rows) == {"github": N, "schedule": N}
