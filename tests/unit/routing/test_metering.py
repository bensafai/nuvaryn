"""Metered model branches beyond the order contract."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

import pytest
from pydantic_ai import Agent, BinaryContent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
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
