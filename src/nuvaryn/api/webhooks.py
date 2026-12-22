"""`POST /webhooks/{source}/{instance}`: verify, then store, nothing else."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import DBAPIError

from nuvaryn.adapters.ledger.repo import SqlEventInbox
from nuvaryn.api.auth import error_responses
from nuvaryn.ingestion.domain.events import Duplicate, InvalidSignature, UnstorablePayload
from nuvaryn.ingestion.ports import EventNormalizer, SignatureVerifier
from nuvaryn.ingestion.webhook import GitHubNormalizer, GitHubVerifier
from nuvaryn.orchestration.ports import Clock
from nuvaryn.settings.models import IngestionSettings

type Adapter = tuple[SignatureVerifier, Callable[[str], EventNormalizer]]

_log = logging.getLogger(__name__)
# shortcut: the delivery id header of the only adapter (GitHub), move it onto the adapter with a
# second source
_DELIVERY_HEADER = "x-github-delivery"
# Seconds a sender should wait before redelivering while the ledger is down.
_RETRY_AFTER_S = "5"


class Accepted(BaseModel):
    """202 body of a stored or redelivered event. `duplicate`: the delivery was already stored."""

    event_id: int
    duplicate: bool


class WebhookError(BaseModel):
    error: str


def _reject(
    error: str,
    status: int,
    source: str,
    instance: str,
    request: Request,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Refuse the delivery and log who sent it, never the body."""
    delivery = request.headers.get(_DELIVERY_HEADER, "-")
    # %r: path segments and the header are sender-controlled, no forged log lines
    _log.warning(
        "webhook rejected: %s source=%r instance=%r delivery=%r", error, source, instance, delivery
    )
    return JSONResponse({"error": error}, status_code=status, headers=headers)


class _TooLarge(Exception):
    pass


async def _read_limited(request: Request, limit: int) -> bytes:
    """Raw body, refused as soon as it passes `limit`, so a huge body is never buffered whole."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise _TooLarge
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise _TooLarge
    return bytes(body)


def webhook_router(
    ingestion: IngestionSettings, inbox: SqlEventInbox, clock: Clock, max_body_bytes: int
) -> APIRouter:
    adapters: dict[str, Adapter] = {"github": (GitHubVerifier(clock), GitHubNormalizer)}
    router = APIRouter()

    @router.post(
        "/webhooks/{source}/{instance}",
        status_code=202,
        response_model=Accepted,
        responses=error_responses(400, 401, 404, 413, 503, model=WebhookError),
    )
    async def receive(source: str, instance: str, request: Request) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        configured = ingestion.sources.get(source, {}).get(instance)
        if configured is None or source not in adapters:
            return _reject("unknown_source", 404, source, instance, request)
        try:
            body = await _read_limited(request, max_body_bytes)
        except _TooLarge:
            return _reject("body_too_large", 413, source, instance, request)
        verifier, normalizer = adapters[source]
        try:
            delivery = verifier.verify(request.headers, body, configured.secrets)
        except InvalidSignature:
            return _reject("invalid_signature", 401, source, instance, request)
        try:
            payload: object = json.loads(body)
        except (ValueError, RecursionError):
            payload = None
        if not isinstance(payload, dict):
            return _reject("invalid_payload", 400, source, instance, request)
        event = normalizer(instance).normalize(delivery, payload)  # pyright: ignore[reportUnknownArgumentType]
        try:
            result = await inbox.store(event)
        except UnstorablePayload:  # a redelivery would fail the same way
            return _reject("invalid_payload", 400, source, instance, request)
        except DBAPIError:
            # Nothing was stored: the sender must redeliver, so answer retryable (spec Edge Cases)
            return _reject(
                "ledger_unavailable",
                503,
                source,
                instance,
                request,
                {"Retry-After": _RETRY_AFTER_S},
            )
        return JSONResponse(
            {"event_id": result.id, "duplicate": isinstance(result, Duplicate)}, status_code=202
        )

    return router
