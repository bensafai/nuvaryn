"""`provider_model` for `openai_compatible` entries."""

import pytest

from nuvaryn.runtime.roles import provider_model
from nuvaryn.settings import Settings
from nuvaryn.settings.models import ModelEntry

pytest.importorskip("openai")

from pydantic_ai.models.openai import OpenAIChatModel

COMPATIBLE = ModelEntry(provider="openai_compatible", model="local", base_url="http://vllm:8000/v1")


def _settings(providers: dict[str, object] | None = None) -> Settings:
    return Settings.model_validate({"budget": {"daily_cap_usd": "5"}, "providers": providers or {}})


def test_openai_compatible_uses_the_chat_completions_model() -> None:
    model = provider_model(COMPATIBLE, _settings())

    # compatible servers (vLLM, Ollama, LiteLLM) speak Chat Completions, not the Responses API
    assert isinstance(model, OpenAIChatModel)
    assert model.model_name == "local"
    assert str(model.client.base_url).rstrip("/") == "http://vllm:8000/v1"


def test_openai_compatible_never_falls_back_to_the_openai_env_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://env-url/v1")

    model = provider_model(COMPATIBLE, _settings())

    assert isinstance(model, OpenAIChatModel)
    assert model.client.api_key != "sk-env-key"
    assert str(model.client.base_url).rstrip("/") == "http://vllm:8000/v1"


def test_openai_compatible_uses_its_configured_key() -> None:
    settings = _settings({"openai_compatible": {"api_key": "sk-configured"}})

    model = provider_model(COMPATIBLE, settings)

    assert isinstance(model, OpenAIChatModel)
    assert model.client.api_key == "sk-configured"


def test_openai_compatible_requires_a_base_url_instead_of_reading_openai_base_url() -> None:
    with pytest.raises(ValueError, match="base_url"):
        ModelEntry(provider="openai_compatible", model="local")
