"""1,000 concurrent pairs of conflicting decisions, one over the control API and one over
the CLI's decision path, have exactly one winner per pair on SQLite and PostgreSQL.

The CLI side calls the same `service(...).decide(..., decider(settings))` that `nvrn approvals
approve|reject` runs, without a CliRunner per decision: CliRunner swaps process-wide stdio and
cannot run 1,000 times concurrently.
"""

from __future__ import annotations

import random
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal

import anyio
import httpx
import pytest

from integration.test_executor_protocol import _rows, _settings  # pyright: ignore[reportPrivateUsage]
from integration.test_restart_survival import _propose  # pyright: ignore[reportPrivateUsage]
from integration.test_run_limits import T0  # pyright: ignore[reportPrivateUsage]
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.api.app import create_app
from nuvaryn.cli.commands.approvals import decider, service
from nuvaryn.governance.ports import ApprovalConflict
from nuvaryn.settings import Settings
from nuvaryn.settings.models import ApiSettings, DatabaseSettings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.databases import Database, database_url, engine_for

pytestmark = pytest.mark.conflicting_decisions
PAIRS = 1_000
CONCURRENCY = 50  # pairs in flight at once
type Decision = Literal["approve", "reject"]


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
async def setup(
    request: pytest.FixtureRequest, project: Path, tmp_path: Path
) -> AsyncIterator[tuple[Settings, SqlLedger]]:
    database: Database = request.param
    async with database_url(request.config, database, tmp_path) as url:
        base = _settings(project)
        tokens = {"ops": {"scope": "approve", "values": ["a-1"]}}
        settings = base.model_copy(
            update={
                "database": DatabaseSettings(url=url),
                "api": ApiSettings.model_validate(base.api.model_dump() | {"tokens": tokens}),
            }
        )
        engine = engine_for(url)
        await upgrade_head(engine)
        yield settings, SqlLedger(engine, ControllableClock(T0))
        await engine.dispose()


async def test_one_winner_per_conflicting_pair(setup: tuple[Settings, SqlLedger]) -> None:
    settings, ledger = setup
    pending = [await _propose(ledger, f"k{i}") for i in range(PAIRS)]
    app = create_app(settings, ledger, ControllableClock(T0))
    winners: dict[int, list[str]] = {approval_id: [] for approval_id, _ in pending}
    rng = random.Random(11)  # noqa: S311 - test data, not crypto
    limiter = anyio.CapacityLimiter(CONCURRENCY)

    async def over_api(
        client: httpx.AsyncClient, approval_id: int, digest: str, d: Decision
    ) -> None:
        response = await client.post(
            f"/api/v1/approvals/{approval_id}/decision",
            json={"decision": d, "plan_hash": digest},
            headers={"Authorization": "Bearer a-1"},
        )
        if response.status_code == 200:
            winners[approval_id].append("api")
        else:
            assert (response.status_code, response.json()["error"]["code"]) == (
                409,
                "already_decided",
            )

    async def over_cli(approval_id: int, digest: str, d: Decision) -> None:
        try:
            await service(ledger, settings).decide(approval_id, d, digest, decider(settings), None)
        except ApprovalConflict as exc:
            assert exc.reason == "already_decided"  # noqa: PT017 - one of 2,000 concurrent calls
        else:
            winners[approval_id].append("cli")

    async def pair(client: httpx.AsyncClient, approval_id: int, digest: str) -> None:
        api_decision: Decision = rng.choice(["approve", "reject"])
        cli_decision: Decision = "reject" if api_decision == "approve" else "approve"
        async with limiter, anyio.create_task_group() as tg:
            tg.start_soon(over_api, client, approval_id, digest, api_decision)
            tg.start_soon(over_cli, approval_id, digest, cli_decision)

    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as client,
        anyio.create_task_group() as tg,
    ):
        for approval_id, digest in pending:
            tg.start_soon(pair, client, approval_id, digest)

    assert all(len(w) == 1 for w in winners.values()), "a pair without exactly one winner"
    rows: list[dict[str, Any]] = await _rows(ledger, s.approvals)
    assert len(rows) == PAIRS
    for row in rows:
        assert row["state"] in ("approved", "rejected")
        assert row["decider"].split(":")[0] == winners[row["id"]][0]
    channels = {w[0] for w in winners.values()}
    assert channels == {"api", "cli"}  # both channels won some pairs
