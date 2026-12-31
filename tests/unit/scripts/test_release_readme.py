"""The project page on PyPI shows README.md, where links relative to the repository are dead."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
BLOB = "https://github.com/bensafai/nuvaryn/blob/v1.2.3/"
RAW = "https://raw.githubusercontent.com/bensafai/nuvaryn/v1.2.3/"


def _absolute(text: str) -> str:
    spec = importlib.util.spec_from_file_location("r", ROOT / "scripts" / "release_readme.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.absolute(text, "v1.2.3")


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("[q](docs/quickstart.md)", f"[q]({BLOB}docs/quickstart.md)"),
        ("[l](docs/limits.md#cost)", f"[l]({BLOB}docs/limits.md#cost)"),
        ('<a href="LICENSE">', f'<a href="{BLOB}LICENSE">'),
        ('<img src="docs/a.svg" alt="x">', f'<img src="{RAW}docs/a.svg" alt="x">'),
        ('<source srcset="docs/b.svg">', f'<source srcset="{RAW}docs/b.svg">'),
    ],
)
def test_a_relative_link_points_at_the_released_tag(source: str, expected: str) -> None:
    assert _absolute(source) == expected


@pytest.mark.parametrize(
    "text", ["[s](#project-status)", "[p](https://pypi.org/)", '<img src="https://a.b/c.svg">']
)
def test_anchors_and_absolute_links_stay(text: str) -> None:
    assert _absolute(text) == text


def test_the_readme_has_no_relative_link_left_and_every_target_exists() -> None:
    text = _absolute((ROOT / "README.md").read_text(encoding="utf-8"))

    targets = re.findall(r'\]\(([^)\s]+)\)|(?:href|src|srcset)="([^"]+)"', text)
    links = [a or b for a, b in targets]
    assert [x for x in links if not x.startswith(("https://", "#"))] == []
    paths = [x.removeprefix(BLOB).removeprefix(RAW).split("#")[0] for x in links]
    ours = [p for p in paths if p and not p.startswith("https://")]
    assert len(ours) > 40
    assert [p for p in ours if not (ROOT / p).is_file()] == []
