"""Secret files with nested names."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from nuvaryn.settings import load_settings


def test_nested_secret_file_maps_with_the_env_delimiter(
    project: Callable[..., Path],
) -> None:
    root = project()
    secrets = root / "secrets"
    secrets.mkdir()
    (secrets / "NUVARYN_PROVIDERS__OPENAI__API_KEY").write_text("sk-file\n", encoding="utf-8")
    loaded = load_settings(root, env={"NUVARYN_SECRETS_DIR": str(secrets)})
    key = loaded.settings.providers["openai"].api_key
    assert key is not None
    assert key.get_secret_value() == "sk-file"  # trailing newline stripped
    assert loaded.provenance["providers.openai.api_key"].layer == "secret_file"


def test_secret_file_beats_env(project: Callable[..., Path]) -> None:
    root = project()
    secrets = root / "secrets"
    secrets.mkdir()
    (secrets / "NUVARYN_PROVIDERS__OPENAI__API_KEY").write_text("sk-file", encoding="utf-8")
    env = {"NUVARYN_SECRETS_DIR": str(secrets), "NUVARYN_PROVIDERS__OPENAI__API_KEY": "sk-env"}
    key = load_settings(root, env=env).settings.providers["openai"].api_key
    assert key is not None
    assert key.get_secret_value() == "sk-file"  # source 5 > source 4
