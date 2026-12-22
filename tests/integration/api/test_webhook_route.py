"""Webhook route and health probes."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select

from nuvaryn import hooks
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.api.app import create_app
from nuvaryn.settings.models import Settings
from nuvaryn.testing.clock import ControllableClock

T0 = 1_800_000_000_000_000
SECRET = "s3cret"  # noqa: S105 - test fixture
BODY = json.dumps({"action": "opened", "sender": {"login": "octocat"}, "issue": {}}).encode()


def _settings(max_body_bytes: int = 4096) -> Settings:
    return Settings.model_validate(
        {
            "budget": {"daily_cap_usd": "1"},
            "api": {"max_body_bytes": max_body_bytes},
            "ingestion": {"sources": {"github": {"github.com": {"secrets": [SECRET]}}}},
        }
    )


def _headers(body: bytes, *, secret: str = SECRET, delivery: str = "d-1") -> dict[str, str]:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {
        "X-GitHub-Event": "issues",
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": f"sha256={digest}",
        "Content-Type": "application/json",
    }


async def _make(tmp_path: Path, settings: Settings, *, migrate: bool = True) -> SqlLedger:
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{tmp_path / 'ledger.db'}")
    if migrate:
        await upgrade_head(engine)
    return SqlLedger(engine, ControllableClock(T0))


@pytest.fixture
async def ledger(tmp_path: Path) -> AsyncIterator[SqlLedger]:
    ledger = await _make(tmp_path, _settings())
    yield ledger
    await ledger.engine.dispose()


def _client(ledger: SqlLedger, settings: Settings | None = None) -> httpx.AsyncClient:
    app = create_app(settings or _settings(), ledger, ControllableClock(T0))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _count(ledger: SqlLedger, table: object) -> int:
    async with ledger.transaction() as session:
        stmt = select(func.count()).select_from(table)  # pyright: ignore[reportArgumentType]
        return (await session.connection.execute(stmt)).scalar_one()


async def test_valid_delivery_is_stored_and_accepted(ledger: SqlLedger) -> None:
    async with _client(ledger) as client:
        response = await client.post(
            "/webhooks/github/github.com", content=BODY, headers=_headers(BODY)
        )

    assert response.status_code == 202
    assert response.json() == {"event_id": response.json()["event_id"], "duplicate": False}
    async with ledger.transaction() as session:
        row = (await session.connection.execute(select(s.trigger_events))).one()
    assert (row.delivery_id, row.event_type, row.actor) == ("d-1", "issues.opened", "octocat")
    # No agent work in the request path: the dispatcher assigns the outcome later.
    assert row.state == "received"
    assert await _count(ledger, s.runs) == 0


async def test_the_request_path_fires_no_lifecycle_hook(ledger: SqlLedger) -> None:
    # Hooks are project code: running them here would put agent-side work in the request.
    seen: list[hooks.HookEvent] = []

    @hooks.on("event_received")
    async def received(e: hooks.EventReceived) -> None:  # pyright: ignore[reportUnusedFunction]
        seen.append(e)

    try:
        async with _client(ledger) as client:
            response = await client.post(
                "/webhooks/github/github.com", content=BODY, headers=_headers(BODY)
            )
    finally:
        hooks.reset()

    assert response.status_code == 202
    assert seen == []


async def test_redelivery_is_accepted_without_a_second_row(ledger: SqlLedger) -> None:
    async with _client(ledger) as client:
        url = "/webhooks/github/github.com"
        first = await client.post(url, content=BODY, headers=_headers(BODY))
        again = await client.post(url, content=BODY, headers=_headers(BODY))

    assert again.status_code == 202
    assert again.json() == {"event_id": first.json()["event_id"], "duplicate": True}
    assert await _count(ledger, s.trigger_events) == 1


@pytest.mark.parametrize("headers", ["wrong-secret", "missing"])
async def test_bad_signature_is_401_and_persists_nothing(ledger: SqlLedger, headers: str) -> None:
    sent = _headers(BODY, secret="wrong")  # noqa: S106 - test fixture
    if headers == "missing":
        del sent["X-Hub-Signature-256"]
    async with _client(ledger) as client:
        response = await client.post("/webhooks/github/github.com", content=BODY, headers=sent)

    assert response.status_code == 401
    assert await _count(ledger, s.trigger_events) == 0


async def test_body_over_the_limit_is_413_before_verification(ledger: SqlLedger) -> None:
    big = b"x" * 200
    unsigned = {"X-GitHub-Event": "issues", "X-GitHub-Delivery": "d-big"}
    async with _client(ledger, _settings(max_body_bytes=100)) as client:
        response = await client.post("/webhooks/github/github.com", content=big, headers=unsigned)

    assert response.status_code == 413
    assert await _count(ledger, s.trigger_events) == 0


@pytest.mark.parametrize("path", ["/webhooks/gitlab/x", "/webhooks/github/ghe.example"])
async def test_unknown_source_or_instance_is_404(ledger: SqlLedger, path: str) -> None:
    async with _client(ledger) as client:
        response = await client.post(path, content=BODY, headers=_headers(BODY))
    assert response.status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b'{"action": "opened", "x": NaN}',
        b'{"action": "opened", "x": 1e999}',
    ],
    ids=["text", "nan", "infinity"],
)
async def test_signed_body_that_is_not_storable_json_is_400(ledger: SqlLedger, body: bytes) -> None:
    async with _client(ledger) as client:
        response = await client.post(
            "/webhooks/github/github.com", content=body, headers=_headers(body)
        )
    assert response.status_code == 400
    assert await _count(ledger, s.trigger_events) == 0


async def test_extreme_nesting_is_never_a_server_error(ledger: SqlLedger) -> None:
    body = b'{"x": ' + b"[" * 100_000 + b"]" * 100_000 + b"}"
    async with _client(ledger, _settings(max_body_bytes=10**6)) as client:
        response = await client.post(
            "/webhooks/github/github.com", content=body, headers=_headers(body)
        )
    # the depth the JSON parser accepts differs between Python versions
    assert response.status_code in (202, 400)
    assert await _count(ledger, s.trigger_events) == (response.status_code == 202)


async def test_health_probes(ledger: SqlLedger) -> None:
    async with _client(ledger) as client:
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/readyz")).status_code == 200


async def test_readyz_is_503_with_pending_migrations(tmp_path: Path) -> None:
    ledger = await _make(tmp_path, _settings(), migrate=False)
    try:
        async with _client(ledger) as client:
            assert (await client.get("/healthz")).status_code == 200
            assert (await client.get("/readyz")).status_code == 503
    finally:
        await ledger.engine.dispose()


@pytest.mark.parametrize(
    ("path", "headers", "reason"),
    [
        ("/webhooks/github/github.com", _headers(BODY, secret="wrong"), "invalid_signature"),  # noqa: S106 - test fixture
        ("/webhooks/github/ghe.example", _headers(BODY), "unknown_source"),
    ],
)
async def test_rejected_webhook_is_logged_with_its_identity_but_no_body(
    ledger: SqlLedger,
    caplog: pytest.LogCaptureFixture,
    path: str,
    headers: dict[str, str],
    reason: str,
) -> None:
    caplog.set_level("WARNING", logger="nuvaryn.api.webhooks")
    async with _client(ledger) as client:
        await client.post(path, content=BODY, headers=headers)

    [record] = [r for r in caplog.records if r.name == "nuvaryn.api.webhooks"]
    message = record.getMessage()
    assert record.levelname == "WARNING"
    for part in (reason, "github", path.rsplit("/", 1)[1], "d-1"):
        assert part in message
    assert "octocat" not in message  # never the body


async def test_oversized_webhook_is_logged_as_body_too_large(
    ledger: SqlLedger, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("WARNING", logger="nuvaryn.api.webhooks")
    unsigned = {"X-GitHub-Event": "issues", "X-GitHub-Delivery": "d-big"}
    async with _client(ledger, _settings(max_body_bytes=100)) as client:
        await client.post("/webhooks/github/github.com", content=b"x" * 200, headers=unsigned)

    [record] = [r for r in caplog.records if r.name == "nuvaryn.api.webhooks"]
    assert "body_too_large" in record.getMessage()
    assert "d-big" in record.getMessage()


async def test_an_unreachable_ledger_answers_a_retryable_503_without_agent_work(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The directory does not exist, so every connection attempt fails like a down database.
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{tmp_path / 'gone' / 'ledger.db'}")
    ledger = SqlLedger(engine, ControllableClock(T0))
    try:
        async with _client(ledger) as client:
            response = await client.post(
                "/webhooks/github/github.com", content=BODY, headers=_headers(BODY)
            )
    finally:
        await engine.dispose()

    assert response.status_code == 503
    assert response.json() == {"error": "ledger_unavailable"}
    assert response.headers["retry-after"] == "5"
    # The sender retries; nothing beyond the store is attempted in the request path.
    assert "d-1" in caplog.text
    assert BODY.decode() not in caplog.text
