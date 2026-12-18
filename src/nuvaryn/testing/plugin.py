"""Nuvaryn pytest plugin.

Model requests are blocked for the whole session. A test goes live only with the marker
`nuvaryn_live` and the option `--nuvaryn-live` together, and only for its own duration.
"""

from __future__ import annotations

import functools
import os
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pydantic_ai.models
import pytest

from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import MockExecutor
from nuvaryn.agents.registry import load_registry
from nuvaryn.api.app import create_app
from nuvaryn.ingestion.dispatcher import work_item_rules
from nuvaryn.routing.metering import MeteredModel
from nuvaryn.routing.ports import Embedder
from nuvaryn.settings import Settings, load_settings
from nuvaryn.settings.sources import SETTINGS_FILE
from nuvaryn.testing import databases
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.runtime import Runtime, make_fake_embedder, make_fake_model
from nuvaryn.testing.webhooks import signed_webhook_request

LIVE_MARKER = "nuvaryn_live"
LIVE_OPTION = "--nuvaryn-live"
SKIP_REASON = f"live test: run with {LIVE_OPTION}"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        LIVE_OPTION,
        action="store_true",
        default=False,
        help=f"run tests marked {LIVE_MARKER} against real models (never in CI)",
    )
    databases.add_option(parser)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", f"{LIVE_MARKER}: may send real model requests")
    pydantic_ai.models.ALLOW_MODEL_REQUESTS = False


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption(LIVE_OPTION):
        return
    skip = pytest.mark.skip(reason=SKIP_REASON)
    for item in items:
        if item.get_closest_marker(LIVE_MARKER) is not None:
            item.add_marker(skip)


def _is_live(request: pytest.FixtureRequest) -> bool:
    marked = request.node.get_closest_marker(LIVE_MARKER) is not None
    return marked and bool(request.config.getoption(LIVE_OPTION))


@pytest.fixture(autouse=True)
def _nuvaryn_model_requests(request: pytest.FixtureRequest) -> Iterator[None]:
    """Lift the session block for a live test only, restored on teardown even after failure."""
    with pydantic_ai.models.override_allow_model_requests(_is_live(request)):
        yield


@pytest.fixture
def nuvaryn_settings(request: pytest.FixtureRequest) -> Settings:
    """Test-profile settings of the project under test (`models.offline` forced)."""
    root = Path(request.config.rootpath)
    # shortcut: a project without nuvaryn.toml gets a 1 USD cap, read from the file once it exists.
    cli = {} if (root / SETTINGS_FILE).is_file() else {"budget.daily_cap_usd": "1.00"}
    settings = load_settings(root, env=os.environ, cli=cli, profile="test").settings
    return settings.override(models__offline=False) if _is_live(request) else settings


@pytest.fixture
def clock() -> ControllableClock:
    return ControllableClock()


@pytest.fixture
async def ledger(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    clock: ControllableClock,
    nuvaryn_settings: Settings,
) -> AsyncIterator[SqlLedger]:
    """Temporary ledger migrated to head, one per test: SQLite, or PostgreSQL with
    `--nuvaryn-db=<postgresql URL>`. Follows the project's dispatch rules and budget day."""
    chosen = request.config.getoption(databases.DB_OPTION)
    database: databases.Database = "sqlite" if chosen in (None, "sqlite") else "postgres"
    async with databases.database_url(request.config, database, tmp_path) as url:
        engine = databases.engine_for(url)
        try:
            await upgrade_head(engine)
            yield SqlLedger(
                engine,
                clock,
                work_item_rules=work_item_rules(nuvaryn_settings),
                budget_timezone=nuvaryn_settings.budget.timezone,
            )
        finally:
            await engine.dispose()


@pytest.fixture
def fake_model(nuvaryn_settings: Settings) -> Callable[..., MeteredModel]:
    """Factory: `fake_model(function=None, *, role="default", **TestModel kwargs)`."""
    return functools.partial(make_fake_model, nuvaryn_settings)


@pytest.fixture
def fake_embedder(nuvaryn_settings: Settings) -> Callable[..., Embedder]:
    """Factory: `fake_embedder(meter, *, dimensions=8)`, deterministic per embedding role."""
    return functools.partial(make_fake_embedder, nuvaryn_settings.models)


@pytest.fixture
def mock_executor() -> type[MockExecutor]:
    """The `MockExecutor` class: `mock_executor(action_type)` builds one."""
    return MockExecutor


@pytest.fixture
def runtime(
    ledger: SqlLedger,
    clock: ControllableClock,
    nuvaryn_settings: Settings,
    fake_model: Callable[..., MeteredModel],
) -> Runtime:
    """The project's agents in process on the test clock, every model role a `TestModel`."""
    models = {role: fake_model(role=role) for role in nuvaryn_settings.models.roles}
    return Runtime(ledger, clock, nuvaryn_settings, load_registry(nuvaryn_settings), models)


@pytest.fixture
def signed_webhook(nuvaryn_settings: Settings) -> Callable[..., dict[str, Any]]:
    """Factory: `client.post(**signed_webhook("github", "issues.opened", payload))`."""
    return functools.partial(signed_webhook_request, nuvaryn_settings.ingestion)


@pytest.fixture
async def api_client(
    nuvaryn_settings: Settings, ledger: SqlLedger, clock: ControllableClock
) -> AsyncIterator[httpx.AsyncClient]:
    """An `httpx.AsyncClient` over the ASGI app, writing to the `ledger` fixture."""
    transport = httpx.ASGITransport(app=create_app(nuvaryn_settings, ledger, clock))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
