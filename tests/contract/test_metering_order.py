"""Metering order and fail-closed paths."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

import pytest
from pydantic_ai import Agent
from pydantic_ai.capabilities import ModelFallback
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RequestUsage

from nuvaryn.routing.domain.pricing import Price
from nuvaryn.routing.guard_capability import RunSentinel
from nuvaryn.routing.metering import MeteredModel, OfflineRefusal, RunMeter, UnmeteredModelError
from nuvaryn.routing.roles import resolve_role
from nuvaryn.settings.models import ModelsSettings
from nuvaryn.types import CallActuals, FencedRef, NewCallRecord

MODELS = ModelsSettings.model_validate(
    {
        "roles": {
            "default": {"chain": [{"provider": "openai", "model": "fn", "max_output_tokens": 256}]}
        }
    }
)
TEST_PRICE = Price(input_per_mtok=Decimal(1), output_per_mtok=Decimal(2))


@dataclass
class _Prices:
    version: str = "test-prices"

    def price(self, provider: str, model: str) -> Price | None:
        return TEST_PRICE


@dataclass
class _RecordingSink:
    log: list[str]
    opened: list[NewCallRecord] = field(default_factory=list[NewCallRecord])
    closed: list[CallActuals] = field(default_factory=list[CallActuals])

    async def open(self, rec: NewCallRecord) -> int:
        self.log.append("open")
        self.opened.append(rec)
        return len(self.opened)

    async def close(self, call_id: int, actual: CallActuals) -> None:
        self.log.append("close")
        self.closed.append(actual)


def _answering(log: list[str], seen: list[ModelSettings | None]) -> FunctionModel:
    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        log.append("request")
        seen.append(info.model_settings)
        return ModelResponse(
            parts=[TextPart("ok")], usage=RequestUsage(input_tokens=10, output_tokens=5)
        )

    return FunctionModel(answer, model_name="fn")


def _metered(wrapped: Model, *, offline: bool = False) -> MeteredModel:
    return MeteredModel(
        wrapped,
        route=resolve_role(MODELS, "default"),
        prices=_Prices(),
        fallback=None,
        offline=offline,
    )


def _meter(sink: _RecordingSink) -> RunMeter:
    return RunMeter(
        sink=sink, run=FencedRef(7, 3), attempt_no=1, reservation_id=11, max_output_tokens=1000
    )


async def test_call_record_opens_before_the_request_and_closes_after() -> None:
    log: list[str] = []
    seen: list[ModelSettings | None] = []
    sink = _RecordingSink(log)
    agent = Agent(output_type=str)

    result = await agent.run(
        "hi", model=_metered(_answering(log, seen)), capabilities=[RunSentinel(_meter(sink))]
    )

    assert result.output == "ok"
    assert log == ["open", "request", "close"]
    rec = sink.opened[0]
    assert (rec.run, rec.attempt_no, rec.reservation_id) == (FencedRef(7, 3), 1, 11)
    assert (rec.kind, rec.role, rec.chain_index) == ("inference", "default", 0)
    assert (rec.provider, rec.model, rec.output_ceiling_tokens) == ("openai", "fn", 256)
    assert rec.input_bound_method == "utf8_bytes"
    assert rec.input_tokens_bound > 0
    assert rec.worst_case_nanos > 0
    assert (rec.price_snapshot_version, rec.price_estimated) == ("test-prices", False)
    assert seen[0] is not None
    assert seen[0].get("max_tokens") == 256
    closed = sink.closed[0]
    assert (closed.input_tokens, closed.output_tokens) == (10, 5)
    assert closed.answered_model == "fn"
    assert closed.actual_nanos == 10 * 1000 + 5 * 2000
    assert not closed.ceiling_breached
    assert closed.error is None


async def test_a_failed_request_closes_its_record_with_the_error_class() -> None:
    log: list[str] = []
    sink = _RecordingSink(log)

    def fail(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        log.append("request")
        raise ModelHTTPError(503, "fn")

    with pytest.raises(ModelHTTPError):
        await Agent(output_type=str).run(
            "hi",
            model=_metered(FunctionModel(fail, model_name="fn")),
            capabilities=[RunSentinel(_meter(sink))],
        )

    assert log == ["open", "request", "close"]
    assert sink.closed[0].error == "ModelHTTPError"
    assert sink.closed[0].actual_nanos is None


async def test_a_metered_model_without_a_bound_run_refuses() -> None:
    log: list[str] = []
    with pytest.raises(UnmeteredModelError):
        await Agent(output_type=str).run("hi", model=_metered(_answering(log, [])))
    assert log == []


async def test_the_sentinel_refuses_an_unmetered_model() -> None:
    log: list[str] = []
    sink = _RecordingSink(log)
    with pytest.raises(UnmeteredModelError):
        await Agent(output_type=str).run(
            "hi", model=_answering(log, []), capabilities=[RunSentinel(_meter(sink))]
        )
    assert log == []


async def test_the_sentinel_refuses_a_model_a_capability_swaps_in() -> None:
    log: list[str] = []
    sink = _RecordingSink(log)

    def fail(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        log.append("metered")
        raise ModelHTTPError(503, "fn")

    unmetered_log: list[str] = []
    agent = Agent(output_type=str, capabilities=[ModelFallback(_answering(unmetered_log, []))])

    with pytest.raises(UnmeteredModelError):
        await agent.run(
            "hi",
            model=_metered(FunctionModel(fail, model_name="fn")),
            capabilities=[RunSentinel(_meter(sink))],
        )

    assert log == ["open", "metered", "close"]
    assert unmetered_log == []


class _NetworkModel(Model):
    """Stands in for a provider model: any request would leave the process."""

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        raise AssertionError("network access in offline mode")

    @property
    def model_name(self) -> str:
        return "net"

    @property
    def system(self) -> str:
        return "openai"


async def test_offline_mode_refuses_before_any_network_access() -> None:
    log: list[str] = []
    sink = _RecordingSink(log)
    with pytest.raises(OfflineRefusal):
        await Agent(output_type=str).run(
            "hi",
            model=_metered(_NetworkModel(), offline=True),
            capabilities=[RunSentinel(_meter(sink))],
        )
    assert log == []


async def test_offline_mode_still_meters_the_function_model() -> None:
    log: list[str] = []
    sink = _RecordingSink(log)
    await Agent(output_type=str).run(
        "hi",
        model=_metered(_answering(log, []), offline=True),
        capabilities=[RunSentinel(_meter(sink))],
    )
    assert log == ["open", "request", "close"]
