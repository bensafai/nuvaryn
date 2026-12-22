"""Metered embedder: same reservation, call record and price path as models.

pydantic-ai 2.81.0 `EmbeddingModel.embed(inputs, *, input_type, settings) -> EmbeddingResult` with
`embeddings` and `usage` (`pydantic_ai/embeddings/base.py`, `result.py`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import anyio
from pydantic_ai.embeddings import EmbeddingModel
from pydantic_ai.embeddings.test import TestEmbeddingModel
from pydantic_ai.exceptions import ModelAPIError

from nuvaryn.routing.domain.pricing import Price, cost_nanos, effective_price
from nuvaryn.routing.domain.worst_case import utf8_input_bound, worst_case_nanos
from nuvaryn.routing.metering import USAGE_NOT_REPORTED, OfflineRefusal, RunMeter
from nuvaryn.routing.ports import PriceBook
from nuvaryn.routing.roles import ResolvedRole, resolve_chain
from nuvaryn.settings.models import ModelsSettings
from nuvaryn.types import CallActuals, NewCallRecord


class MeteredEmbedder:
    def __init__(
        self,
        models: Mapping[str, Sequence[EmbeddingModel]],  # per role, one model per chain entry
        settings: ModelsSettings,
        *,
        prices: PriceBook,
        fallback: Price | None,
        offline: bool,
        meter: RunMeter,
    ) -> None:
        self._models = models
        self._settings = settings
        self._prices = prices
        self._fallback = fallback
        self._offline = offline
        self._meter = meter

    async def embed(self, texts: Sequence[str], *, role: str) -> Sequence[Sequence[float]]:
        """Each chain entry in order until one answers, as `FallbackModel` does for inference."""
        routes = resolve_chain(self._settings, role, embedding=True)
        *fallbacks, last = list(zip(routes, self._models[role], strict=True))
        for route, model in fallbacks:
            try:
                return await self._embed(texts, route, model)
            except ModelAPIError:
                continue
        return await self._embed(texts, *last)

    async def _embed(
        self, texts: Sequence[str], route: ResolvedRole, model: EmbeddingModel
    ) -> Sequence[Sequence[float]]:
        role = route.role
        if self._offline and not isinstance(model, TestEmbeddingModel):
            raise OfflineRefusal(f"models.offline is set, refusing {model.model_name}")
        entry, meter = route.entry, self._meter
        price, estimated = effective_price(
            self._prices.price(entry.provider, entry.model),
            self._fallback,
            provider=entry.provider,
            model=entry.model,
        )
        bound = utf8_input_bound(texts, [])
        call_id = await meter.sink.open(
            NewCallRecord(
                run=meter.run,
                attempt_no=meter.attempt_no,
                reservation_id=meter.reservation_id,
                kind="embedding",
                role=role,
                chain_index=route.chain_index,
                provider=entry.provider,
                model=entry.model,
                output_ceiling_tokens=0,
                input_tokens_bound=bound,
                input_bound_method="utf8_bytes",
                worst_case_nanos=worst_case_nanos(price, input_bound=bound, output_ceiling=0),
                price_snapshot_version=self._prices.version,
                price_estimated=estimated,
            )
        )
        try:
            timeout = self._settings.request_timeout_s
            try:  # EmbeddingSettings has no timeout field in 2.81.0
                with anyio.fail_after(timeout):
                    result = await model.embed(list(texts), input_type="document")
            except TimeoutError:  # a provider timeout, so the chain falls back as for inference
                raise ModelAPIError(model.model_name, f"no answer within {timeout}s") from None
        except BaseException as exc:
            await meter.sink.close(call_id, CallActuals(error=type(exc).__name__))
            raise
        tokens = result.usage.input_tokens
        reported = tokens > 0 or bound == 0  # as in MeteredModel: unknown cost is not zero cost
        await meter.sink.close(
            call_id,
            CallActuals(
                answered_provider=result.provider_name,
                answered_model=result.model_name,
                input_tokens=tokens,
                output_tokens=0,
                actual_nanos=cost_nanos(price, input_tokens=tokens, output_tokens=0)
                if reported
                else None,
                error=None if reported else USAGE_NOT_REPORTED,
            ),
        )
        return result.embeddings
