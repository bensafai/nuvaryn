"""Signed webhook requests for tests and `nvrn simulate` (hooks-and-test-plugin.md)."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from collections.abc import Mapping
from typing import Any

from nuvaryn.settings.models import IngestionSettings


def signed_webhook_request(
    ingestion: IngestionSettings,
    source: str,
    event_type: str,
    payload: Mapping[str, Any],
    *,
    instance: str | None = None,
    delivery: str | None = None,
) -> dict[str, Any]:
    """Keyword arguments for `client.post(**...)`: a GitHub delivery signed with the first secret
    of the instance (the only or first configured one by default).

    `event_type` is `<event>` or `<event>.<action>`. An action missing from the payload is added.
    """
    if source != "github":
        raise ValueError(f"no signed webhook format for source {source!r}")
    instances = ingestion.sources.get(source, {})
    name = instance if instance is not None else next(iter(instances), None)
    if name is None or name not in instances:
        raise ValueError(f"no secret configured for ingestion.sources.{source}.{name}")
    event, _, action = event_type.partition(".")
    body = dict(payload)
    if action and body.setdefault("action", action) != action:
        raise ValueError(f"payload action {body['action']!r} contradicts {event_type!r}")
    content = json.dumps(body).encode()
    secret = instances[name].secrets[0].get_secret_value().encode()
    digest = hmac.new(secret, content, hashlib.sha256).hexdigest()
    return {
        "url": f"/webhooks/{source}/{name}",
        "content": content,
        "headers": {
            "X-GitHub-Event": event,
            "X-GitHub-Delivery": delivery or uuid.uuid4().hex,
            "X-Hub-Signature-256": f"sha256={digest}",
            "Content-Type": "application/json",
        },
    }
