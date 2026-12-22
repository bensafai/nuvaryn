"""Model Routing, Cost & Telemetry ports."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from nuvaryn.routing.domain.ceilings import CeilingBreached as CeilingBreached
from nuvaryn.routing.domain.ceilings import CeilingUnenforceable as CeilingUnenforceable
from nuvaryn.routing.domain.ceilings import OutputBudgetExhausted as OutputBudgetExhausted
from nuvaryn.routing.domain.offline import OfflineRefusal as OfflineRefusal
from nuvaryn.routing.domain.pricing import Price
from nuvaryn.routing.domain.pricing import UnpricedModel as UnpricedModel
from nuvaryn.types import CallActuals, FencedRef, NewCallRecord


class MeteringSink(Protocol):
    async def open(self, rec: NewCallRecord) -> int: ...  # raises BudgetExceeded, StaleFencingToken
    async def close(self, call_id: int, actual: CallActuals) -> None: ...  # StaleFencingToken


@dataclass
class RunMeter:
    """The run a metered model books against. Mutable: it tracks the run's output tokens."""

    sink: MeteringSink
    run: FencedRef
    attempt_no: int
    reservation_id: int
    max_output_tokens: int | None
    used_output_tokens: int = 0

    @property
    def remaining_output_tokens(self) -> int | None:
        if self.max_output_tokens is None:
            return None
        return self.max_output_tokens - self.used_output_tokens


class PriceBook(Protocol):
    version: str  # e.g. "genai-prices==0.3.0+ovr:<sha8>"

    def price(self, provider: str, model: str) -> Price | None: ...


class Embedder(Protocol):
    async def embed(self, texts: Sequence[str], *, role: str) -> Sequence[Sequence[float]]: ...


class TelemetryExporter(Protocol):
    """Optional span export. Secret-looking attribute names are never exported."""

    def span(
        self, name: str, attributes: Mapping[str, str | int | float]
    ) -> AbstractContextManager[None]: ...
