"""Shared contract suite for `SignatureVerifier` and `EventNormalizer`, parametrized over the
webhook adapters (GitHub in Phase 1)."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from nuvaryn.ingestion.domain.events import InvalidSignature
from nuvaryn.ingestion.ports import EventNormalizer, SignatureVerifier
from nuvaryn.ingestion.webhook import GitHubNormalizer, GitHubVerifier
from nuvaryn.testing.clock import ControllableClock

T0 = 1_800_000_000_000_000
FIXTURES = Path(__file__).parent / "fixtures"


def _github_sign(body: bytes, secret: str) -> dict[str, str]:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature-256": f"sha256={digest}"}


@dataclass(frozen=True)
class Adapter:
    source: str
    verifier: Callable[[], SignatureVerifier]
    normalizer: Callable[[str], EventNormalizer]
    sign: Callable[[bytes, str], dict[str, str]]


ADAPTERS = [
    Adapter(
        "github",
        lambda: GitHubVerifier(ControllableClock(T0)),
        GitHubNormalizer,
        _github_sign,
    ),
]


@pytest.fixture(params=ADAPTERS, ids=[a.source for a in ADAPTERS])
def adapter(request: pytest.FixtureRequest) -> Adapter:
    return request.param


def _recorded(source: str) -> list[dict[str, Any]]:
    return [
        json.loads(p.read_text(encoding="utf-8"))
        for p in sorted((FIXTURES / source).glob("*.json"))
    ]


def _first(source: str) -> tuple[dict[str, str], bytes]:
    fixture = _recorded(source)[0]
    return fixture["headers"], json.dumps(fixture["payload"]).encode()


def test_valid_signature_passes(adapter: Adapter) -> None:
    headers, body = _first(adapter.source)
    delivery = adapter.verifier().verify(
        headers | adapter.sign(body, "s3cret"), body, [SecretStr("s3cret")]
    )
    assert delivery.received_at == T0


@pytest.mark.parametrize("signed_with", ["wrong", None])
def test_invalid_or_missing_signature_fails(adapter: Adapter, signed_with: str | None) -> None:
    headers, body = _first(adapter.source)
    if signed_with is not None:
        headers = headers | adapter.sign(body, signed_with)
    with pytest.raises(InvalidSignature):
        adapter.verifier().verify(headers, body, [SecretStr("s3cret")])


def test_tampered_body_fails(adapter: Adapter) -> None:
    headers, body = _first(adapter.source)
    signed = headers | adapter.sign(body, "s3cret")
    with pytest.raises(InvalidSignature):
        adapter.verifier().verify(signed, body + b" ", [SecretStr("s3cret")])


def test_no_configured_secret_fails(adapter: Adapter) -> None:
    headers, body = _first(adapter.source)
    with pytest.raises(InvalidSignature):
        adapter.verifier().verify(headers | adapter.sign(body, "s3cret"), body, [])


@pytest.mark.parametrize("signed_with", ["old", "new"])
def test_both_secrets_are_valid_during_the_overlap_window(
    adapter: Adapter, signed_with: str
) -> None:
    headers, body = _first(adapter.source)
    secrets = [SecretStr("old"), SecretStr("new")]
    adapter.verifier().verify(headers | adapter.sign(body, signed_with), body, secrets)


def test_header_names_are_case_insensitive(adapter: Adapter) -> None:
    headers, body = _first(adapter.source)
    lowered = {k.lower(): v for k, v in (headers | adapter.sign(body, "s3cret")).items()}
    adapter.verifier().verify(lowered, body, [SecretStr("s3cret")])


def _micros(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp() * 1_000_000)


@pytest.mark.parametrize("index", range(len(_recorded("github"))))
def test_normalizer_yields_stable_fields_for_every_recorded_fixture(
    adapter: Adapter, index: int
) -> None:
    fixture = _recorded(adapter.source)[index]
    body = json.dumps(fixture["payload"]).encode()
    headers = fixture["headers"] | adapter.sign(body, "s3cret")
    verifier, normalizer = adapter.verifier(), adapter.normalizer("github.com")

    first = normalizer.normalize(
        verifier.verify(headers, body, [SecretStr("s3cret")]), fixture["payload"]
    )
    again = normalizer.normalize(
        verifier.verify(headers, body, [SecretStr("s3cret")]), fixture["payload"]
    )

    expected = fixture["expected"]
    assert first.source == adapter.source
    assert first.source_instance == "github.com"
    assert first.delivery_id == again.delivery_id
    assert first.delivery_id == next(
        v for k, v in fixture["headers"].items() if k.lower().endswith("delivery")
    )
    assert first.event_type == expected["event_type"]
    assert first.actor == expected["actor"]
    assert first.event_time == _micros(expected["event_time"])
    assert first.target_agent is None
    assert first.payload == fixture["payload"]
    assert first.trace_id


def test_a_non_ascii_signature_is_invalid_not_an_error(adapter: Adapter) -> None:
    headers, body = _first(adapter.source)
    signed = headers | {"X-Hub-Signature-256": "sha256=\u00e9"}
    with pytest.raises(InvalidSignature):
        adapter.verifier().verify(signed, body, [SecretStr("s3cret")])
