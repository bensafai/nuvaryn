"""Metered model: every model request of a run passes through here.

Built once per role entry, bound to a run by the run sentinel (guard_capability.py). Order per
request: offline refusal, ceiling, input bound, price, write-ahead call record, request, close.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any, cast

from pydantic import TypeAdapter
from pydantic_ai import RunContext
from pydantic_ai.messages import (
    CachePoint,
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    UserPromptPart,
    is_multi_modal_content,
)
from pydantic_ai.models import Model, ModelRequestContext, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

from nuvaryn.routing.domain.ceilings import CeilingBreached as CeilingBreached
from nuvaryn.routing.domain.ceilings import select_ceiling
from nuvaryn.routing.domain.offline import OfflineRefusal as OfflineRefusal
from nuvaryn.routing.domain.pricing import Price, cost_nanos, effective_price
from nuvaryn.routing.domain.worst_case import utf8_input_bound, worst_case_nanos
from nuvaryn.routing.ports import PriceBook
from nuvaryn.routing.ports import RunMeter as RunMeter
from nuvaryn.routing.roles import ResolvedRole
from nuvaryn.types import CallActuals, NewCallRecord

_PARAMS = TypeAdapter(ModelRequestParameters)
USAGE_NOT_REPORTED = "usage_not_reported"  # call record error, its actual cost stays unknown


class UnmeteredModelError(Exception):
    """A request would bypass metering: refused (fail closed)."""


class UnboundedInput(Exception):
    """The request has non-text input whose token count has no byte bound."""


class MeteredModel(WrapperModel):
    def __init__(
        self,
        wrapped: Model,
        *,
        route: ResolvedRole,
        prices: PriceBook,
        fallback: Price | None,
        offline: bool,
        meter: RunMeter | None = None,
    ) -> None:
        super().__init__(wrapped)
        self.route = route
        self.prices = prices
        self.fallback = fallback
        self.offline = offline
        self.meter = meter

    def bound(self, meter: RunMeter) -> MeteredModel:
        return MeteredModel(
            self.wrapped,
            route=self.route,
            prices=self.prices,
            fallback=self.fallback,
            offline=self.offline,
            meter=meter,
        )

    def _refuse_offline(self) -> None:
        # TestModel and FunctionModel never leave the process and stay metered.
        if self.offline and not isinstance(self.wrapped, TestModel | FunctionModel):
            raise OfflineRefusal(f"models.offline is set, refusing {self.wrapped.model_id}")

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        meter = self.meter
        if meter is None:
            raise UnmeteredModelError("metered model used outside a run (no run sentinel)")
        self._refuse_offline()
        entry = self.route.entry
        settings: dict[str, Any] = dict(model_settings or {})
        ceiling = select_ceiling(
            provider=entry.provider,
            model=entry.model,
            entry_ceiling=entry.max_output_tokens,
            requested=settings.get("max_tokens"),
            remaining=meter.remaining_output_tokens,
            reasoning=_reasoning(settings, model_request_parameters),
            ceiling_enforced=entry.ceiling_enforced,
        )
        settings["max_tokens"] = ceiling
        bound = _input_bound(messages, model_request_parameters)
        price, estimated = effective_price(
            self.prices.price(entry.provider, entry.model),
            self.fallback,
            provider=entry.provider,
            model=entry.model,
        )
        call_id = await meter.sink.open(
            NewCallRecord(
                run=meter.run,
                attempt_no=meter.attempt_no,
                reservation_id=meter.reservation_id,
                kind="inference",
                role=self.route.role,
                chain_index=self.route.chain_index,
                provider=entry.provider,
                model=entry.model,
                output_ceiling_tokens=ceiling,
                input_tokens_bound=bound,
                input_bound_method="utf8_bytes",
                worst_case_nanos=worst_case_nanos(
                    price,
                    input_bound=bound,
                    output_ceiling=ceiling,
                    cache_writes=_may_write_cache(entry.provider, settings, messages),
                ),
                price_snapshot_version=self.prices.version,
                price_estimated=estimated,
            )
        )
        try:
            response = await self.wrapped.request(
                messages, ModelSettings(**settings), model_request_parameters
            )
        except BaseException as exc:
            # No actual cost: settlement counts this record at its worst case.
            await meter.sink.close(call_id, CallActuals(error=type(exc).__name__))
            raise
        usage = response.usage
        # Every request has input, so no input tokens means the provider reported no usage. Its cost
        # is unknown, not zero: settlement counts the record at its worst case.
        reported = usage.input_tokens > 0
        meter.used_output_tokens += usage.output_tokens if reported else ceiling
        breached = usage.output_tokens > ceiling
        await meter.sink.close(
            call_id,
            CallActuals(
                answered_provider=response.provider_name,
                answered_model=response.model_name,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                actual_nanos=cost_nanos(
                    price,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cache_write_tokens=usage.cache_write_tokens,
                )
                if reported
                else None,
                ceiling_breached=breached,
                error=None if reported else USAGE_NOT_REPORTED,
            ),
        )
        if breached:
            raise CeilingBreached(f"{usage.output_tokens} output tokens above ceiling {ceiling}")
        return response

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        raise UnmeteredModelError("streamed requests are not metered in this release")
        yield  # pragma: no cover

    async def compact_messages(
        self, request_context: ModelRequestContext, *, instructions: str | None = None
    ) -> ModelResponse:
        raise UnmeteredModelError("message compaction is not metered")

    async def batch_create(self, requests: Sequence[Any]) -> Any:
        raise UnmeteredModelError("batch requests are not metered")

    async def count_tokens(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> Any:
        self._refuse_offline()
        return await self.wrapped.count_tokens(messages, model_settings, model_request_parameters)


def _reasoning(settings: Mapping[str, Any], params: ModelRequestParameters) -> bool:
    """Whether the request may produce reasoning tokens, judged conservatively."""
    if params.thinking not in (None, False):
        return True
    return any(
        ("thinking" in key or "reasoning" in key) and value not in (None, False)
        for key, value in settings.items()
    )


def _may_write_cache(
    provider: str, settings: Mapping[str, Any], messages: list[ModelMessage]
) -> bool:
    """Whether the provider may bill prompt cache writes, judged conservatively. Anthropic caches
    only on request, others (OpenAI since GPT-5.6) without being asked."""
    if provider != "anthropic":
        return True
    return any(
        "cache" in key and value not in (None, False) for key, value in settings.items()
    ) or any(
        isinstance(part, UserPromptPart)
        and not isinstance(part.content, str)
        and any(isinstance(item, CachePoint) for item in part.content)
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
    )


def _input_bound(messages: list[ModelMessage], params: ModelRequestParameters) -> int:
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                content = getattr(part, "content", None)
                items = (
                    cast(Sequence[object], content)
                    if isinstance(content, list | tuple)
                    else [content]
                )
                # Retry error details and tool return values are text, bounded by the JSON dump.
                if any(is_multi_modal_content(c) for c in items):
                    # shortcut: no provider count yet, add Model.count_tokens for images.
                    raise UnboundedInput("non-text input has no byte bound on its token count")
    return utf8_input_bound(
        [], [ModelMessagesTypeAdapter.dump_json(messages), _PARAMS.dump_json(params)]
    )
