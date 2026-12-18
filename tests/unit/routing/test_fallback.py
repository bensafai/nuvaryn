"""Fallback chains: each chain entry metered, each attempt recorded with its cost.

pydantic-ai 2.81.0 `models/fallback.py`: `FallbackModel(default_model, *fallback_models,
fallback_on=(ModelAPIError,))` tries each model in order and moves on when one raises
`ModelAPIError`. `get_wrapper_model` receives a `FallbackModel` whole (capabilities/abstract.py).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

import anyio
import pytest
from pydantic_ai import Agent
from pydantic_ai.embeddings import EmbeddingResult
from pydantic_ai.embeddings.settings import EmbeddingSettings
from pydantic_ai.embeddings.test import TestEmbeddingModel
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from nuvaryn.routing.domain.pricing import Price
from nuvaryn.routing.embedder import MeteredEmbedder
from nuvaryn.routing.guard_capability import RunSentinel
from nuvaryn.routing.metering import MeteredModel, RunMeter, UnmeteredModelError
from nuvaryn.routing.roles import ResolvedRole, chain_model, resolve_chain
from nuvaryn.settings.models import ModelsSettings
from nuvaryn.types import CallActuals, FencedRef, NewCallRecord

MODELS = ModelsSettings.model_validate(
    {
        "roles": {
            "triage": {
                "chain": [
                    {"provider": "anthropic", "model": "first", "max_output_tokens": 64},
                    {
                        "provider": "openai_compatible",
                        "model": "second",
                        "base_url": "http://q",
                        "max_output_tokens": 64,
                    },
                ]
            },
            "single": {"chain": [{"provider": "openai", "model": "only"}]},
        },
        "embedding_roles": {
            "search": {
                "chain": [
                    {"provider": "openai", "model": "emb-a"},
                    {"provider": "google", "model": "emb-b"},
                ]
            }
        },
    }
)


@dataclass
class _Prices:
    version: str = "v"

    def price(self, provider: str, model: str) -> Price | None:
        return Price(Decimal(1), Decimal(1))


@dataclass
class _Sink:
    opened: list[NewCallRecord] = field(default_factory=list[NewCallRecord])
    closed: list[CallActuals] = field(default_factory=list[CallActuals])

    async def open(self, rec: NewCallRecord) -> int:
        self.opened.append(rec)
        return len(self.opened)

    async def close(self, call_id: int, actual: CallActuals) -> None:
        self.closed.append(actual)


def _meter(sink: _Sink) -> RunMeter:
    return RunMeter(
        sink=sink, run=FencedRef(1, 1), attempt_no=1, reservation_id=1, max_output_tokens=None
    )


def _down(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    raise ModelAPIError("first", "provider unavailable")


def _up(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    usage = RequestUsage(input_tokens=2, output_tokens=3)
    return ModelResponse(parts=[TextPart("ok")], usage=usage, model_name="second")


def _metered(route: ResolvedRole) -> Model:
    answer = _down if route.chain_index == 0 else _up
    return MeteredModel(
        FunctionModel(answer, model_name=route.entry.model),
        route=route,
        prices=_Prices(),
        fallback=None,
        offline=False,
    )


def test_the_chain_comes_from_settings_in_order() -> None:
    routes = resolve_chain(MODELS, "triage")

    assert [(r.chain_index, r.entry.provider, r.entry.model) for r in routes] == [
        (0, "anthropic", "first"),
        (1, "openai_compatible", "second"),
    ]
    assert routes[1].entry.base_url == "http://q"  # an OpenAI-compatible endpoint, settings only


def test_a_single_entry_role_is_the_metered_model_itself() -> None:
    model = chain_model(resolve_chain(MODELS, "single"), _metered)

    assert isinstance(model, MeteredModel)


def test_a_chain_is_a_fallback_model_over_metered_entries() -> None:
    model = chain_model(resolve_chain(MODELS, "triage"), _metered)

    assert isinstance(model, FallbackModel)
    assert [type(m) for m in model.models] == [MeteredModel, MeteredModel]


async def test_a_provider_error_falls_back_and_both_attempts_are_recorded_with_cost() -> None:
    sink = _Sink()
    model = chain_model(resolve_chain(MODELS, "triage"), _metered)

    result = await Agent(output_type=str).run(
        "hi", model=model, capabilities=[RunSentinel(_meter(sink))]
    )

    assert result.output == "ok"
    assert [(r.role, r.chain_index, r.provider) for r in sink.opened] == [
        ("triage", 0, "anthropic"),
        ("triage", 1, "openai_compatible"),
    ]
    assert [c.error for c in sink.closed] == ["ModelAPIError", None]
    assert sink.closed[1].actual_nanos == (2 + 3) * 1000


async def test_a_fallback_chain_with_an_unmetered_entry_is_refused() -> None:
    sink = _Sink()
    metered = _metered(resolve_chain(MODELS, "triage")[1])
    model = FallbackModel(FunctionModel(_up), metered)

    with pytest.raises(UnmeteredModelError):
        await Agent(output_type=str).run(
            "hi", model=model, capabilities=[RunSentinel(_meter(sink))]
        )
    assert sink.opened == []


class _DownEmbedding(TestEmbeddingModel):
    async def embed(
        self,
        inputs: str | Sequence[str],
        *,
        input_type: object,
        settings: EmbeddingSettings | None = None,
    ) -> EmbeddingResult:
        raise ModelAPIError(self.model_name, "provider unavailable")


async def test_embedding_roles_fall_back_the_same_way() -> None:
    sink = _Sink()
    embedder = MeteredEmbedder(
        {"search": [_DownEmbedding("emb-a"), TestEmbeddingModel("emb-b", dimensions=4)]},
        MODELS,
        prices=_Prices(),
        fallback=None,
        offline=False,
        meter=_meter(sink),
    )

    [vector] = await embedder.embed(["text"], role="search")

    assert len(vector) == 4
    assert [(r.chain_index, r.provider, r.model) for r in sink.opened] == [
        (0, "openai", "emb-a"),
        (1, "google", "emb-b"),
    ]
    assert sink.closed[0].error == "ModelAPIError"
    assert sink.closed[1].error is None


class _HangingEmbedding(TestEmbeddingModel):
    async def embed(
        self,
        inputs: str | Sequence[str],
        *,
        input_type: object,
        settings: EmbeddingSettings | None = None,
    ) -> EmbeddingResult:
        await anyio.sleep(60)
        raise AssertionError("unreachable")


async def test_an_embedding_call_past_request_timeout_falls_back() -> None:
    """`models.request_timeout_s` bounds each embedding request."""
    sink = _Sink()
    embedder = MeteredEmbedder(
        {"search": [_HangingEmbedding("emb-a"), TestEmbeddingModel("emb-b", dimensions=4)]},
        MODELS.model_copy(update={"request_timeout_s": 0.01}),
        prices=_Prices(),
        fallback=None,
        offline=False,
        meter=_meter(sink),
    )

    with anyio.fail_after(5):
        [vector] = await embedder.embed(["text"], role="search")

    assert len(vector) == 4
    assert sink.closed[0].error == "ModelAPIError"
