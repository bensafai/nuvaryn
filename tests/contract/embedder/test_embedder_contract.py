"""Shared Embedder contract."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

import pytest
from pydantic_ai.embeddings import EmbeddingModel, EmbeddingResult
from pydantic_ai.embeddings.settings import EmbeddingSettings
from pydantic_ai.embeddings.test import TestEmbeddingModel
from pydantic_ai.usage import RequestUsage

from nuvaryn.routing.domain.pricing import Price
from nuvaryn.routing.embedder import MeteredEmbedder
from nuvaryn.routing.metering import OfflineRefusal, RunMeter
from nuvaryn.routing.ports import Embedder
from nuvaryn.settings.models import ModelsSettings
from nuvaryn.testing.runtime import make_fake_embedder
from nuvaryn.types import CallActuals, FencedRef, NewCallRecord

MODELS = ModelsSettings.model_validate(
    {"embedding_roles": {"search": {"chain": [{"provider": "openai", "model": "emb"}]}}}
)


@dataclass
class _Prices:
    version: str = "test-prices"

    def price(self, provider: str, model: str) -> Price | None:
        return Price(input_per_mtok=Decimal(2), output_per_mtok=Decimal(0))


@dataclass
class _Sink:
    log: list[str]
    opened: list[NewCallRecord] = field(default_factory=list[NewCallRecord])
    closed: list[CallActuals] = field(default_factory=list[CallActuals])

    async def open(self, rec: NewCallRecord) -> int:
        self.log.append("open")
        self.opened.append(rec)
        return 1

    async def close(self, call_id: int, actual: CallActuals) -> None:
        self.log.append("close")
        self.closed.append(actual)


class _LoggingTestModel(TestEmbeddingModel):
    def __init__(self, log: list[str]) -> None:
        super().__init__("emb", dimensions=4)
        self.log = log

    async def embed(
        self,
        inputs: str | Sequence[str],
        *,
        input_type: str = "document",
        settings: EmbeddingSettings | None = None,
    ) -> EmbeddingResult:
        self.log.append("embed")
        return await super().embed(inputs, input_type="document", settings=settings)


class _NetworkEmbeddingModel(EmbeddingModel):
    async def embed(
        self,
        inputs: str | Sequence[str],
        *,
        input_type: str = "document",
        settings: EmbeddingSettings | None = None,
    ) -> EmbeddingResult:
        raise AssertionError("network access in offline mode")

    @property
    def model_name(self) -> str:
        return "net"

    @property
    def system(self) -> str:
        return "openai"


def _meter(sink: _Sink) -> RunMeter:
    return RunMeter(
        sink=sink, run=FencedRef(5, 2), attempt_no=1, reservation_id=9, max_output_tokens=None
    )


def _embedder(model: EmbeddingModel, sink: _Sink, *, offline: bool = False) -> Embedder:
    return MeteredEmbedder(
        {"search": [model]},
        MODELS,
        prices=_Prices(),
        fallback=None,
        offline=offline,
        meter=_meter(sink),
    )


Make = Callable[[_Sink], Embedder]


def _metered(sink: _Sink) -> Embedder:
    return _embedder(_LoggingTestModel([]), sink)


def _fake(sink: _Sink) -> Embedder:
    return make_fake_embedder(MODELS, _meter(sink), prices=_Prices(), dimensions=4)


@pytest.fixture(params=[_metered, _fake], ids=["metered", "fake_embedder"])
def make(request: pytest.FixtureRequest) -> Make:
    return request.param


async def test_one_vector_per_text_with_the_model_dimensions_deterministically(make: Make) -> None:
    embedder = make(_Sink([]))
    first = await embedder.embed(["a", "bb", "ccc"], role="search")
    again = await embedder.embed(["a", "bb", "ccc"], role="search")
    assert [len(v) for v in first] == [4, 4, 4]
    assert [list(v) for v in first] == [list(v) for v in again]


async def test_embedding_call_record_is_written_before_the_call() -> None:
    log: list[str] = []
    sink = _Sink(log)
    await _embedder(_LoggingTestModel(log), sink).embed(["hello"], role="search")
    assert log == ["open", "embed", "close"]
    rec = sink.opened[0]
    assert (rec.kind, rec.role, rec.provider, rec.model) == ("embedding", "search", "openai", "emb")
    assert (rec.run, rec.reservation_id, rec.output_ceiling_tokens) == (FencedRef(5, 2), 9, 0)
    assert rec.input_tokens_bound == len(b"hello")
    assert rec.worst_case_nanos == 5 * 2000


async def test_cost_is_booked_from_the_reported_usage(make: Make) -> None:
    sink = _Sink([])
    await make(sink).embed(["hello"], role="search")
    closed = sink.closed[0]
    assert closed.input_tokens is not None
    assert closed.actual_nanos == closed.input_tokens * 2000
    assert closed.answered_model == "emb"


async def test_offline_mode_refuses_before_any_network_access() -> None:
    log: list[str] = []
    with pytest.raises(OfflineRefusal):
        await _embedder(_NetworkEmbeddingModel(), _Sink(log), offline=True).embed(
            ["x"], role="search"
        )
    assert log == []


async def test_unknown_role_is_an_error(make: Make) -> None:
    with pytest.raises(LookupError, match="'summary'"):
        await make(_Sink([])).embed(["x"], role="summary")


async def test_an_answer_without_usage_has_no_actual_cost() -> None:
    class Silent(TestEmbeddingModel):
        async def embed(self, *args: Any, **kwargs: Any) -> EmbeddingResult:
            return replace(await super().embed(*args, **kwargs), usage=RequestUsage())

    sink = _Sink([])

    await _embedder(Silent("emb", dimensions=4), sink).embed(["some text"], role="search")

    assert (sink.closed[0].actual_nanos, sink.closed[0].error) == (None, "usage_not_reported")
