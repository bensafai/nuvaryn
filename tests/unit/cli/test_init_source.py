"""`nvrn init` run from a local checkout points the new project at that checkout."""

from __future__ import annotations

import tomllib
from pathlib import Path

from nuvaryn.cli.commands import init


def test_a_local_install_becomes_a_uv_source(tmp_path: Path) -> None:
    checkout = tmp_path / "my src" / "nuvaryn"  # a space survives the URL and the TOML quoting
    direct_url = f'{{"url": "{checkout.as_uri()}", "dir_info": {{"editable": true}}}}'
    source = tomllib.loads(init.uv_source(direct_url))["tool"]["uv"]["sources"]["nuvaryn"]
    assert Path(source["path"]) == checkout
    assert source["editable"] is True


def test_a_package_index_install_needs_no_source() -> None:
    assert init.uv_source(None) == ""
    assert init.uv_source('{"url": "https://example.org/nuvaryn.whl", "archive_info": {}}') == ""
