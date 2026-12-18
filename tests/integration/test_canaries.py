"""Canary values in every secret setting appear 0 times in the ledger, logs, traces, CLI
output, and API responses after a full flow.

Secret settings (`SecretStr` in settings/models.py): `database.password`,
`providers.<name>.api_key`, `ingestion.sources.<source>.<instance>.secrets`,
`api.tokens.<name>.values`, `integrations.github.<instance>.read_token` and `.write_token`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Generator, Mapping
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from integration.conftest import project, run_cli  # noqa: F401  # pyright: ignore[reportUnusedImport]
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.adapters.mock.executor import MockExecutor
from nuvaryn.agents.registry import load_registry
from nuvaryn.api.app import create_app
from nuvaryn.ingestion.dispatcher import work_item_rules
from nuvaryn.runtime.roles import ledger_engine
from nuvaryn.settings import load_settings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.runtime import Runtime, make_fake_model
from nuvaryn.testing.webhooks import signed_webhook_request

pytestmark = pytest.mark.canaries

CANARIES = {
    "NUVARYN_DATABASE__PASSWORD": "canary-db-7f3a91",
    "NUVARYN_PROVIDERS__OPENAI__API_KEY": "canary-openai-2c8e44",
    "NUVARYN_INGESTION__SOURCES__GITHUB__MAIN__SECRETS": '["canary-whsec-9b1d07"]',
    "NUVARYN_API__TOKENS__OPS__VALUES": '["canary-token-5e6f12"]',
    "NUVARYN_INTEGRATIONS__GITHUB__MAIN__READ_TOKEN": "canary-ghread-41aa0c",
    "NUVARYN_INTEGRATIONS__GITHUB__MAIN__WRITE_TOKEN": "canary-ghwrite-d29e5b",
}
VALUES = [
    "canary-db-7f3a91",
    "canary-openai-2c8e44",
    "canary-whsec-9b1d07",
    "canary-token-5e6f12",
    "canary-ghread-41aa0c",
    "canary-ghwrite-d29e5b",
]
OPS = {"Authorization": "Bearer canary-token-5e6f12"}
PLAN: dict[str, Any] = {"conclusion": "c", "actions": [{"type": "note", "params": {"text": "x"}}]}


class _Recorder:
    def __init__(self) -> None:
        self.spans: list[tuple[str, dict[str, str | int | float]]] = []

    def span(
        self, name: str, attributes: Mapping[str, str | int | float]
    ) -> AbstractContextManager[None]:
        @contextmanager
        def record() -> Generator[None]:
            self.spans.append((name, dict(attributes)))
            yield

        return record()


def _leaks(corpus: str) -> list[str]:
    return [v for v in VALUES if v in corpus]


async def _dump(ledger: SqlLedger) -> str:
    async with ledger.engine.connect() as conn:
        rows = [
            [dict(r) for r in (await conn.execute(select(t))).mappings()]
            for t in s.metadata.sorted_tables
        ]
    return json.dumps(rows, default=str)


async def test_canary_secrets_never_leak(
    project: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    for key, value in CANARIES.items():
        monkeypatch.setenv(key, value)
    toml = project / "nuvaryn.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8") + '[api.tokens.ops]\nscope = "approve"\n', encoding="utf-8"
    )
    caplog.set_level(logging.DEBUG)
    settings = load_settings(project, profile="dev").settings
    engine = ledger_engine(settings, project)
    clock = ControllableClock()
    ledger = SqlLedger(engine, clock, work_item_rules=work_item_rules(settings))
    models = {"default": make_fake_model(settings, custom_output_args=PLAN)}
    runtime = Runtime(ledger, clock, settings, load_registry(settings), models)
    recorder = _Recorder()
    runtime.telemetry = recorder
    runtime.executors["triage"]["note"] = MockExecutor("note")
    responses: list[str] = []
    try:
        transport = httpx.ASGITransport(app=create_app(settings, ledger, clock))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:

            async def call(method: str, path: str = "", **kwargs: Any) -> httpx.Response:
                response = await client.request(method, kwargs.pop("url", path), **kwargs)
                responses.append(f"{response.status_code} {response.headers} {response.text}")
                return response

            webhook = signed_webhook_request(
                settings.ingestion, "github", "issues.opened", {"issue": {"number": 1}}
            )
            assert (await call("POST", **webhook)).status_code == 202
            await call(
                "POST",
                "/webhooks/github/main",
                content=b"{}",
                headers={"X-Hub-Signature-256": "sha256=00"},
            )
            body = {"agent": "triage", "work_key_fields": {"key": "a"}}
            assert (
                await call("POST", "/api/v1/dispatch", json=body, headers=OPS)
            ).status_code == 202
            await runtime.drain()
            approvals = (await call("GET", "/api/v1/approvals", headers=OPS)).json()["items"]
            [approval] = [a for a in approvals if a["state"] == "pending"]
            decision = {"decision": "approve", "plan_hash": approval["plan_hash"]}
            url = f"/api/v1/approvals/{approval['id']}/decision"
            assert (await call("POST", url, json=decision, headers=OPS)).status_code == 200
            await runtime.drain()
            await call("GET", f"/api/v1/runs/{approval['run_id']}", headers=OPS)
            await call("GET", "/api/v1/runs", headers=OPS)
            await call("GET", "/api/v1/events/1", headers=OPS)
            await call("GET", "/api/v1/runs", headers={"Authorization": "Bearer wrong"})
            await call("GET", "/readyz")

        cli: list[str] = []
        for args in (
            ("config:show",),
            ("--json", "config:show"),
            ("doctor",),
            ("--json", "doctor"),
            ("runs", "list"),
            ("--json", "runs", "show", str(approval["run_id"])),
            ("approvals", "list"),
            ("--json", "approvals", "show", str(approval["id"])),
            ("ledger:prune", "--dry-run"),
        ):
            _, out, err = run_cli(project, *args)
            cli.append(out + err)

        corpora = {
            "ledger": await _dump(ledger),
            "logs": "\n".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records),
            "traces": json.dumps(recorder.spans),
            "cli": "\n".join(cli),
            "api": "\n".join(responses),
        }
    finally:
        await engine.dispose()

    assert recorder.spans
    assert {k: _leaks(v) for k, v in corpora.items()} == {k: [] for k in corpora}
