"""Metered model branches beyond the order contract."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, cast

import pytest
from pydantic_ai import Agent, BinaryContent
from pydantic_ai.messages import CachePoint, ModelMessage, ModelResponse, TextPart, UserContent
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RequestUsage

from nuvaryn.routing.domain.pricing import Price
from nuvaryn.routing.guard_capability import RunSentinel
from nuvaryn.routing.metering import CeilingBreached, MeteredModel, RunMeter, UnboundedInput
from nuvaryn.routing.roles import resolve_role
from nuvaryn.settings.models import ModelsSettings
from nuvaryn.types import CallActuals, FencedRef, NewCallRecord

MODELS = ModelsSettings.model_validate(
    {"roles": {"r": {"chain": [{"provider": "openai", "model": "fn", "max_output_tokens": 8}]}}}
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
        return 1

    async def close(self, call_id: int, actual: CallActuals) -> None:
        self.closed.append(actual)


async def _run(prompt: str | list[str | BinaryContent], output_tokens: int, sink: _Sink) -> None:
    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[TextPart("ok")], usage=RequestUsage(input_tokens=1, output_tokens=output_tokens)
        )

    model = MeteredModel(
        FunctionModel(answer, model_name="fn"),
        route=resolve_role(MODELS, "r"),
        prices=_Prices(),
        fallback=None,
        offline=False,
    )
    meter = RunMeter(
        sink=sink, run=FencedRef(1, 1), attempt_no=1, reservation_id=1, max_output_tokens=None
    )
    await Agent(output_type=str).run(prompt, model=model, capabilities=[RunSentinel(meter)])


async def test_output_above_the_ceiling_is_booked_then_stops_the_run() -> None:
    sink = _Sink()
    with pytest.raises(CeilingBreached):
        await _run("hi", output_tokens=9, sink=sink)
    assert sink.closed[0].ceiling_breached
    assert sink.closed[0].actual_nanos == (1 + 9) * 1000


async def test_non_text_input_is_refused_before_the_record_opens() -> None:
    sink = _Sink()
    image = BinaryContent(data=b"\x89PNG", media_type="image/png")
    with pytest.raises(UnboundedInput):
        await _run(["look", image], output_tokens=1, sink=sink)
    assert sink.opened == []


class _Silent(WrapperModel):
    """A provider that answers without `usage`, as some OpenAI-compatible servers do."""

    async def request(self, *args: Any, **kwargs: Any) -> ModelResponse:
        return replace(await self.wrapped.request(*args, **kwargs), usage=RequestUsage())


async def test_an_answer_without_usage_has_no_actual_cost_and_uses_up_its_ceiling() -> None:
    sink = _Sink()
    model = MeteredModel(
        _Silent(FunctionModel(lambda m, i: ModelResponse(parts=[TextPart("ok")]))),
        route=resolve_role(MODELS, "r"),
        prices=_Prices(),
        fallback=None,
        offline=False,
    )
    meter = RunMeter(
        sink=sink, run=FencedRef(1, 1), attempt_no=1, reservation_id=1, max_output_tokens=20
    )

    await Agent(output_type=str).run("hi", model=model, capabilities=[RunSentinel(meter)])

    # settlement counts a record without an actual cost at its worst case
    assert (sink.closed[0].actual_nanos, sink.closed[0].error) == (None, "usage_not_reported")
    assert meter.remaining_output_tokens == 20 - 8


class _WritePrices(_Prices):
    def price(self, provider: str, model: str) -> Price | None:
        return Price(Decimal(1), Decimal(1), cache_write_per_mtok=Decimal(2))


@pytest.mark.parametrize(
    ("provider", "prompt", "settings", "writes"),
    [
        ("openai", ["hi"], {}, True),  # caches without being asked
        ("anthropic", ["hi"], {}, False),
        ("anthropic", ["hi"], {"anthropic_cache": False}, False),
        ("anthropic", ["hi"], {"cache": True}, True),
        ("anthropic", ["hi"], {"anthropic_cache_instructions": "1h"}, True),
        ("anthropic", ["hi", CachePoint()], {}, True),
    ],
)
async def test_cache_writes_are_reserved_and_booked_at_their_own_rate(
    provider: str, prompt: list[UserContent], settings: dict[str, Any], writes: bool
) -> None:
    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        usage = RequestUsage(input_tokens=10, cache_write_tokens=8 if writes else 0)
        return ModelResponse(parts=[TextPart("ok")], usage=usage)

    entry = {"provider": provider, "model": "fn", "max_output_tokens": 8}
    sink = _Sink()
    model = MeteredModel(
        FunctionModel(answer, model_name="fn"),
        route=resolve_role(
            ModelsSettings.model_validate({"roles": {"r": {"chain": [entry]}}}), "r"
        ),
        prices=_WritePrices(),
        fallback=None,
        offline=False,
    )
    meter = RunMeter(
        sink=sink, run=FencedRef(1, 1), attempt_no=1, reservation_id=1, max_output_tokens=None
    )
    await Agent(output_type=str).run(
        prompt,
        model=model,
        model_settings=cast(ModelSettings, settings),
        capabilities=[RunSentinel(meter)],
    )

    [opened], [closed] = sink.opened, sink.closed
    assert opened.worst_case_nanos == (opened.input_tokens_bound * (2 if writes else 1) + 8) * 1000
    assert closed.actual_nanos == (18 if writes else 10) * 1000
