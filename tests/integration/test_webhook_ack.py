"""100% of valid webhooks are acknowledged within 10 s in a burst of 100 deliveries per
minute on the default local setup (uvicorn on loopback, the embedded SQLite ledger file).

The whole minute's deliveries arrive at once, the worst case for one minute.
"""

from __future__ import annotations

import socket
import time
from pathlib import Path

import anyio
import httpx
import pytest
import uvicorn
from sqlalchemy import func, select

from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.api.app import create_app
from nuvaryn.runtime.clock import SystemClock
from nuvaryn.settings.models import Settings
from nuvaryn.testing.webhooks import signed_webhook_request

pytestmark = pytest.mark.webhook_ack

DELIVERIES = 100
ACK_S = 10.0
SETTINGS = Settings.model_validate(
    {
        "budget": {"daily_cap_usd": "1"},
        "ingestion": {"sources": {"github": {"github.com": {"secrets": ["s3cret"]}}}},
    }
)


def _payload(n: int) -> dict[str, object]:
    return {
        "action": "opened",
        "sender": {"login": "octocat"},
        "repository": {"name": "r", "owner": {"login": "o"}},
        "issue": {"number": n},
    }


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_burst_of_100_deliveries_is_acknowledged_within_10_s(tmp_path: Path) -> None:
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{tmp_path / 'ledger.db'}")
    await upgrade_head(engine)
    clock = SystemClock()
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(SETTINGS, SqlLedger(engine, clock), clock),
            host="127.0.0.1",
            port=port,
            log_config=None,
            log_level="warning",
        )
    )
    latencies: list[float] = []
    statuses: list[int] = []

    async def deliver(client: httpx.AsyncClient, n: int) -> None:
        request = signed_webhook_request(SETTINGS.ingestion, "github", "issues", _payload(n))
        started = time.perf_counter()
        response = await client.post(**request)
        latencies.append(time.perf_counter() - started)
        statuses.append(response.status_code)

    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(server.serve)
            while not server.started:  # noqa: ASYNC110 - uvicorn exposes no started event
                await anyio.sleep(0.01)
            limits = httpx.Limits(max_connections=DELIVERIES)
            async with (
                httpx.AsyncClient(
                    base_url=f"http://127.0.0.1:{port}", limits=limits, timeout=60
                ) as client,
                anyio.create_task_group() as burst,
            ):
                for n in range(DELIVERIES):
                    burst.start_soon(deliver, client, n)
            server.should_exit = True

        async with engine.connect() as conn:
            stored = (
                await conn.execute(select(func.count()).select_from(s.trigger_events))
            ).scalar()
    finally:
        await engine.dispose()

    assert statuses == [202] * DELIVERIES
    assert stored == DELIVERIES
    assert max(latencies) < ACK_S, f"slowest acknowledgement {max(latencies):.2f}s"
