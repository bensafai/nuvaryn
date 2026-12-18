"""`nvrn doctor`, the complete check set."""

from __future__ import annotations

import sys
from collections.abc import Generator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import anyio
import pytest
from typer.testing import CliRunner

from integration.cli.test_doctor_basic import (
    TOML,
    _all_installed,  # pyright: ignore[reportPrivateUsage]
    _doctor,  # pyright: ignore[reportPrivateUsage]
    _migrated,  # pyright: ignore[reportPrivateUsage]
)
from integration.conftest import SOURCE
from nuvaryn.cli import preflight
from nuvaryn.cli.main import app
from nuvaryn.testing.databases import postgres_server

ROLE = '[models.roles.default]\nchain = [{ provider = "openai", model = "m" }]\n'
ONLINE = TOML.replace("offline = true", "offline = false")
MODULE = "nvrn_doctor_webhook"


@pytest.fixture(autouse=True)
def _extras(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preflight, "module_available", _all_installed)
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def webhook_agent(tmp_path: Path) -> Generator[str]:
    """Settings lines enabling an agent with a GitHub webhook trigger."""
    source = SOURCE.replace(
        '"triggers": [{"kind": "manual"}]',
        '"triggers": [{"kind": "webhook", "source": "github", "event_types": ["issues"]}]',
    )
    (tmp_path / f"{MODULE}.py").write_text(source, encoding="utf-8")
    sys.path.insert(0, str(tmp_path))
    try:
        yield f'[agents]\nenabled = ["triage"]\n[agents.triage]\ncontract = "{MODULE}:contract"\n'
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop(MODULE, None)


def test_pending_project_migrations_fail(tmp_path: Path) -> None:
    anyio.run(_migrated, tmp_path)
    (tmp_path / "nuvaryn.toml").write_text(TOML, encoding="utf-8")
    args = ["--settings", str(tmp_path / "nuvaryn.toml"), "make:migration", "add notes"]
    assert CliRunner().invoke(app, args, env={"NUVARYN_PROFILE": "dev"}).exit_code == 0

    code, checks = _doctor(tmp_path, TOML)

    assert code == 1
    assert checks["migrations"]["status"] == "fail"
    assert "1 project" in checks["migrations"]["detail"]


def test_provider_credentials_are_checked_per_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    anyio.run(_migrated, tmp_path)
    compatible = (
        '[models.roles.local]\nchain = [{ provider = "openai_compatible", model = "q",'
        ' base_url = "http://localhost:1/v1" }]\n'
    )
    code, checks = _doctor(tmp_path, ONLINE + ROLE)
    assert code == 1  # a fail row, not the settings exit 3 every other command gives
    assert checks["credentials"]["status"] == "fail"
    assert "default: openai" in checks["credentials"]["detail"]

    monkeypatch.setenv("NUVARYN_PROVIDERS__OPENAI__API_KEY", "sk-doctor")
    _, checks = _doctor(tmp_path, ONLINE + ROLE)
    assert checks["credentials"]["status"] == "pass", checks["credentials"]
    assert "default: openai" in checks["credentials"]["detail"]
    assert "sk-doctor" not in str(checks)

    _, checks = _doctor(tmp_path, ONLINE + ROLE + compatible)
    assert checks["credentials"]["status"] == "warn"
    assert "local: openai_compatible" in checks["credentials"]["detail"]


def test_webhook_trigger_needs_a_configured_secret(
    tmp_path: Path, webhook_agent: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    anyio.run(_migrated, tmp_path)

    code, checks = _doctor(tmp_path, TOML + ROLE + webhook_agent)
    assert code == 1
    assert checks["webhooks"]["status"] == "fail"
    assert "github" in checks["webhooks"]["detail"]

    monkeypatch.setenv("NUVARYN_INGESTION__SOURCES__GITHUB__MAIN__SECRETS", '["whsec-doctor"]')
    _, checks = _doctor(tmp_path, TOML + ROLE + webhook_agent)
    assert checks["webhooks"]["status"] == "pass", checks["webhooks"]
    assert "whsec-doctor" not in str(checks)


def test_without_api_tokens_doctor_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    anyio.run(_migrated, tmp_path)

    _, checks = _doctor(tmp_path, TOML)
    assert checks["api-tokens"]["status"] == "warn"

    monkeypatch.setenv("NUVARYN_API__TOKENS__OPS__VALUES", '["tok-doctor"]')
    _, checks = _doctor(tmp_path, TOML + '[api.tokens.ops]\nscope = "approve"\n')
    assert checks["api-tokens"]["status"] == "pass"
    assert "ops (approve)" in checks["api-tokens"]["detail"]
    assert "tok-doctor" not in str(checks)


def _server_toml(url: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """Settings for `url`, its password moved to the environment as settings require."""
    parts = urlsplit(url)
    if parts.password is not None:
        monkeypatch.setenv("NUVARYN_DATABASE__PASSWORD", parts.password)
        host = parts.netloc.rsplit("@", 1)[1]
        url = urlunsplit(parts._replace(netloc=f"{parts.username}@{host}"))
    return TOML.replace("sqlite+aiosqlite:///./var/ledger.db", url)


def test_unreachable_postgresql_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    toml = _server_toml("postgresql+asyncpg://u:pw-doctor@127.0.0.1:1/db", monkeypatch)

    code, checks = _doctor(tmp_path, toml)

    assert code == 1
    assert checks["database"]["status"] == "fail"
    assert checks["filesystem"]["detail"] == "server database"
    assert "pw-doctor" not in str(checks)


def test_postgresql_without_the_driver_is_a_fail_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The missing `postgres` extra surfaces as rows, not a traceback."""
    toml = _server_toml("postgresql+asyncpg://u:pw-doctor@127.0.0.1:1/db", monkeypatch)
    monkeypatch.setitem(sys.modules, "asyncpg", None)  # import asyncpg now raises

    code, checks = _doctor(tmp_path, toml)

    assert code == 1
    assert checks["database"]["status"] == "fail"
    assert checks["migrations"]["status"] == "fail"


@pytest.mark.postgres
def test_reachable_postgresql_passes(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = postgres_server(request.config)
    if url is None:
        pytest.skip("no PostgreSQL server configured")
    code, checks = _doctor(tmp_path, _server_toml(url, monkeypatch))
    assert checks["database"]["status"] == "pass", checks["database"]
    assert checks["database"]["detail"] == "postgresql"
    assert code in (0, 1)  # migrations may be pending on a shared server


def _without_telemetry(name: str) -> bool:
    return name != "opentelemetry.sdk"


def test_missing_extras_are_a_fail_row_with_the_install_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    anyio.run(_migrated, tmp_path)
    monkeypatch.setattr(preflight, "module_available", _without_telemetry)
    code, checks = _doctor(tmp_path, TOML + "[telemetry]\nenabled = true\n")
    assert code == 1  # a fail row, not the preflight exit 4
    assert checks["extras"]["status"] == "fail"
    assert '"nuvaryn[telemetry]"' in checks["extras"]["detail"]


def test_installed_extras_list_telemetry(tmp_path: Path) -> None:
    anyio.run(_migrated, tmp_path)
    _, checks = _doctor(tmp_path, TOML)
    assert checks["extras"]["status"] == "pass"
    assert "telemetry" in checks["extras"]["detail"]
