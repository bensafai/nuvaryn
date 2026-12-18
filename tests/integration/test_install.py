"""One package, two entry points, lean core closure."""

from __future__ import annotations

import shutil
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest

BIN = Path(sys.executable).parent
FORBIDDEN = {"asyncpg", "openai", "anthropic", "google-genai"}


def _out(*cmd: str | Path) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout  # noqa: S603 (fixed argv)


def test_both_entry_points_print_the_same_version() -> None:
    nvrn, nuvaryn = _out(BIN / "nvrn", "--version"), _out(BIN / "nuvaryn", "--version")
    assert nvrn == nuvaryn
    assert version("nuvaryn") in nvrn


def test_core_closure_has_no_driver_provider_sdk_or_exporter() -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv not on PATH")
    lines = _out(uv, "export", "--no-dev", "--no-hashes", "--frozen", "--no-emit-project")
    names = {ln.split("==")[0].strip() for ln in lines.splitlines() if ln and ln[0].isalnum()}
    assert "pydantic-ai-slim" in names
    assert not names & FORBIDDEN
    assert not [n for n in names if n.startswith("opentelemetry-exporter")]
