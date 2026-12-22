"""GitHub webhook verifier and normalizer."""

from __future__ import annotations

import hashlib
import hmac
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import cast

from pydantic import SecretStr

from nuvaryn.ingestion.domain.events import IncomingEvent, InvalidSignature, VerifiedDelivery
from nuvaryn.orchestration.ports import Clock
from nuvaryn.types import Micros

# Most specific object first: a comment event also carries the issue it belongs to.
_TIMED_OBJECTS = ("comment", "review", "pull_request", "issue", "release", "head_commit")
_TIME_FIELDS = ("updated_at", "created_at", "timestamp")


def _header(headers: Mapping[str, str], name: str) -> str | None:
    lowered = name.lower()
    return next((v for k, v in headers.items() if k.lower() == lowered), None)


class GitHubVerifier:
    source = "github"

    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def verify(
        self, headers: Mapping[str, str], raw_body: bytes, secrets: Sequence[SecretStr]
    ) -> VerifiedDelivery:
        signature = _header(headers, "X-Hub-Signature-256") or ""
        delivery = _header(headers, "X-GitHub-Delivery")
        event = _header(headers, "X-GitHub-Event")
        if not signature.startswith("sha256=") or not delivery or not event:
            raise InvalidSignature
        given = signature.removeprefix("sha256=").encode()  # compare_digest refuses non-ASCII str
        # Every secret is compared, so the timing does not reveal which one matched.
        matches = [
            hmac.compare_digest(
                hmac.new(s.get_secret_value().encode(), raw_body, hashlib.sha256)
                .hexdigest()
                .encode(),
                given,
            )
            for s in secrets
        ]
        if not any(matches):
            raise InvalidSignature
        return VerifiedDelivery(delivery, event, self._clock.now())


def _get(obj: object, key: str) -> object:
    return cast("Mapping[str, object]", obj).get(key) if isinstance(obj, Mapping) else None


def _micros(value: object) -> Micros | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return int(parsed.timestamp() * 1_000_000)


def _event_time(payload: Mapping[str, object]) -> Micros | None:
    for name in _TIMED_OBJECTS:
        for field in _TIME_FIELDS:
            t = _micros(_get(payload.get(name), field))
            if t is not None:
                return t
    return None


class GitHubNormalizer:
    source = "github"

    def __init__(self, source_instance: str) -> None:
        self._instance = source_instance

    def normalize(self, delivery: VerifiedDelivery, payload: Mapping[str, object]) -> IncomingEvent:
        action = payload.get("action")
        login = _get(payload.get("sender"), "login")
        return IncomingEvent(
            source="github",
            source_instance=self._instance,
            delivery_id=delivery.delivery_id,
            event_type=f"{delivery.event_name}.{action}"
            if isinstance(action, str)
            else delivery.event_name,
            actor=login if isinstance(login, str) else None,
            event_time=_event_time(payload) or delivery.received_at,
            payload=payload,
            target_agent=None,
            trace_id=uuid.uuid4().hex,
        )
