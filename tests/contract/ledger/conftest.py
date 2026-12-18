from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.databases import Database, database_url, engine_for

from .seed import T0


@pytest.fixture
def contract_clock() -> ControllableClock:
    return ControllableClock(T0)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
async def ledger(
    request: pytest.FixtureRequest, tmp_path: Path, contract_clock: ControllableClock
) -> AsyncIterator[SqlLedger]:
    database: Database = request.param
    async with database_url(request.config, database, tmp_path) as url:
        engine = engine_for(url)
        await upgrade_head(engine)
        yield SqlLedger(engine, contract_clock)
        await engine.dispose()
