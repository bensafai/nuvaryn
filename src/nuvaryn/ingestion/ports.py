"""Trigger Ingestion & Deduplication ports."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from pydantic import SecretStr

from nuvaryn.ingestion.domain.events import IncomingEvent, StoreResult, VerifiedDelivery
from nuvaryn.ingestion.domain.work_keys import work_key_issues as work_key_issues


class EventInbox(Protocol):
    async def store(self, event: IncomingEvent) -> StoreResult: ...


class SignatureVerifier(Protocol):
    source: str

    def verify(
        self, headers: Mapping[str, str], raw_body: bytes, secrets: Sequence[SecretStr]
    ) -> VerifiedDelivery: ...  # raises InvalidSignature

    # Constant-time compare; every secret in the overlap window is tried.


class EventNormalizer(Protocol):
    source: str

    def normalize(
        self, delivery: VerifiedDelivery, payload: Mapping[str, object]
    ) -> IncomingEvent: ...
