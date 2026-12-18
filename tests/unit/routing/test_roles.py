"""Role resolution from settings only."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import nuvaryn
from nuvaryn.routing.roles import resolve_role
from nuvaryn.settings.models import ModelsSettings

MODELS = ModelsSettings.model_validate(
    {
        "roles": {
            "default": {
                "chain": [
                    {"provider": "anthropic", "model": "any-model-a", "max_output_tokens": 2048},
                    {"provider": "openai", "model": "any-model-b"},
                ]
            }
        }
    }
)

# Quoted strings that look like a vendor model identifier
MODEL_ID = re.compile(
    r"""["'](gpt-|chatgpt|claude-|gemini-|qwen|o[1-9]-|llama|mistral|text-embedding)""",
    re.IGNORECASE,
)


def test_role_resolves_to_the_first_chain_entry_from_settings() -> None:
    resolved = resolve_role(MODELS, "default")
    assert (resolved.role, resolved.chain_index) == ("default", 0)
    assert (resolved.entry.provider, resolved.entry.model) == ("anthropic", "any-model-a")


def test_unknown_role_is_an_error_naming_the_configured_roles() -> None:
    with pytest.raises(LookupError, match=r"'summary'.*default"):
        resolve_role(MODELS, "summary")


def test_framework_source_contains_no_model_identifier() -> None:
    package = Path(nuvaryn.__file__).parent
    hits = [
        f"{path.relative_to(package)}:{n}"
        for path in sorted([*package.rglob("*.py"), *package.rglob("*.tmpl")])
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if MODEL_ID.search(line)
    ]
    assert hits == []
