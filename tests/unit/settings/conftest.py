from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

MINIMAL = '[budget]\ndaily_cap_usd = "5.00"\n'


@pytest.fixture
def project(tmp_path: Path) -> Callable[..., Path]:
    def write(toml: str = MINIMAL) -> Path:
        (tmp_path / "nuvaryn.toml").write_text(toml, encoding="utf-8")
        return tmp_path

    return write
