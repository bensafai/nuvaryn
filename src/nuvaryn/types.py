"""Shared value types and errors."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from typing import Literal, NamedTuple

type Micros = int  # UTC epoch microseconds
type UsdNanos = int  # USD * 1e9, rounded up on conversion
type BudgetDay = str  # 'YYYY-MM-DD'

NANOS_PER_USD = 1_000_000_000


def usd_to_nanos(usd: Decimal | int | str) -> UsdNanos:
    """Convert USD to nano-USD, rounding up so every estimate stays conservative."""
    value = Decimal(usd) * NANOS_PER_USD
    if not value.is_finite():
        raise ValueError(f"not a finite amount: {usd}")
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def nanos_to_usd(nanos: UsdNanos) -> Decimal:
    return Decimal(nanos) / NANOS_PER_USD


class FencedRef(NamedTuple):
    id: int
    fencing_token: int


class StaleFencingToken(Exception):
    """Zero rows on a fenced write: the caller lost its claim and must stop."""


class LedgerConflict(Exception):
    """A conditional write lost (CAS or unique constraint)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class NotFound(Exception):
    pass


class BudgetExceeded(Exception):
    """Opening a call record would exceed the attempt's reservation."""


@dataclass(frozen=True, slots=True)
class NewCallRecord:
    """Write-ahead record of one metered request."""

    run: FencedRef
    attempt_no: int
    reservation_id: int
    kind: Literal["inference", "embedding"]
    role: str
    chain_index: int
    provider: str
    model: str
    output_ceiling_tokens: int
    input_tokens_bound: int
    input_bound_method: Literal["provider_count", "utf8_bytes"]
    worst_case_nanos: UsdNanos
    price_snapshot_version: str
    price_estimated: bool


@dataclass(frozen=True, slots=True)
class CallActuals:
    """Actuals reported by the provider when a call record closes."""

    answered_provider: str | None = None
    answered_model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    actual_nanos: UsdNanos | None = None
    ceiling_breached: bool = False
    error: str | None = None


def bigint(value: int) -> int:
    """VALUE, if a ledger column can hold it. A driver fails on a wider number."""
    if not -(2**63) <= value < 2**63:
        raise ValueError("not a 64-bit integer")
    return value


def storable_text(text: str) -> str:
    """TEXT with every unpaired surrogate and NUL character as `?`. JSON input may hold both (an
    emoji cut in half, `\\u0000`), but no driver or model request can encode the first, and
    PostgreSQL refuses the second."""
    return text.encode("utf-8", "replace").decode().replace("\x00", "?")
