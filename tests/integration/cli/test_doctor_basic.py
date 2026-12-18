"""`nvrn doctor`, basic checks."""

from __future__ import annotations

import json
from pathlib import Path

import anyio
import pytest
from typer.testing import CliRunner

from nuvaryn.adapters.ledger import sqlite
from nuvaryn.adapters.ledger.migrations import upgrade_head
from nuvaryn.adapters.ledger.sqlite import create_sqlite_engine
from nuvaryn.cli import preflight
from nuvaryn.cli.main import app

TOML = (
    '[budget]\ndaily_cap_usd = "5"\n[database]\nurl = "sqlite+aiosqlite:///./var/ledger.db"\n'
    "[models]\noffline = true\n"
)
PRICED = '[models.prices.openai.priced-model]\ninput_per_mtok = "1"\noutput_per_mtok = "2"\n'


def _doctor(root: Path, toml: str) -> tuple[int, dict[str, dict[str, str]]]:
    (root / "nuvaryn.toml").write_text(toml, encoding="utf-8")
    args = ["--settings", str(root / "nuvaryn.toml"), "--json", "doctor"]
    result = CliRunner().invoke(app, args, env={"NUVARYN_PROFILE": "dev"})
    return result.exit_code, {c["name"]: c for c in json.loads(result.stdout)}


def _all_installed(name: str) -> bool:
    return True


async def _migrated(root: Path) -> None:
    (root / "var").mkdir()
    engine = create_sqlite_engine(f"sqlite+aiosqlite:///{root / 'var' / 'ledger.db'}")
    await upgrade_head(engine)
    await engine.dispose()


def test_healthy_project_passes(tmp_path: Path) -> None:
    anyio.run(_migrated, tmp_path)
    code, checks = _doctor(tmp_path, TOML)
    assert code == 0, checks
    for name in ("python", "extras", "database", "migrations", "filesystem"):
        assert checks[name]["status"] == "pass", checks[name]


def test_missing_database_fails(tmp_path: Path) -> None:
    code, checks = _doctor(tmp_path, TOML)
    assert code == 1
    assert checks["database"]["status"] == "fail"
    assert "nvrn migrate" in checks["database"]["detail"]


def test_pending_framework_migrations_fail(tmp_path: Path) -> None:
    (tmp_path / "var").mkdir()
    (tmp_path / "var" / "ledger.db").touch()
    code, checks = _doctor(tmp_path, TOML)
    assert code == 1
    assert checks["migrations"]["status"] == "fail"
    assert "nvrn migrate" in checks["migrations"]["detail"]


def test_embedded_database_on_network_filesystem_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    anyio.run(_migrated, tmp_path)
    monkeypatch.setattr(sqlite, "read_mounts", lambda: [("/", "apfs"), (str(tmp_path), "nfs")])
    code, checks = _doctor(tmp_path, TOML)
    assert code == 1
    assert checks["filesystem"]["status"] == "fail"
    assert "nfs" in checks["filesystem"]["detail"]


def test_model_without_price_warns_but_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preflight, "module_available", _all_installed)  # openai extra
    anyio.run(_migrated, tmp_path)
    toml = (
        TOML
        + PRICED
        + '[models.roles.default]\nchain = [{ provider = "openai", model = "priced-model" }]\n'
        + '[models.roles.cheap]\nchain = [{ provider = "openai", model = "unpriced-x" }]\n'
    )
    code, checks = _doctor(tmp_path, toml)
    assert checks["prices"]["status"] == "warn"
    assert "unpriced-x" in checks["prices"]["detail"]
    assert "priced-model" not in checks["prices"]["detail"]
    assert code == 0


def test_models_in_the_bundled_snapshot_are_priced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preflight, "module_available", _all_installed)
    anyio.run(_migrated, tmp_path)
    toml = TOML + '[models.roles.default]\nchain = [{ provider = "openai", model = "gpt-4o" }]\n'
    _, checks = _doctor(tmp_path, toml)
    assert checks["prices"]["status"] == "pass", checks["prices"]
