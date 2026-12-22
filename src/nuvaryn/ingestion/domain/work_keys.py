"""Work-key rendering and validation.

A work key always contains the source instance, so keys from two GitHub hosts or from a schedule
and a webhook never collide. Manual dispatch does not render the contract format: it has none of
the source fields, so its key is `<agent>:manual/<key>`.
"""

from __future__ import annotations

import hashlib
import string
from collections.abc import Iterable, Mapping
from typing import cast

COMMON_FIELDS = frozenset({"source", "source_instance"})
SOURCE_FIELDS: Mapping[str, frozenset[str]] = {
    "github": COMMON_FIELDS | {"host", "owner", "repo", "number"},
    "schedule": COMMON_FIELDS | {"schedule"},
}
SOURCE_INSTANCE_FIELDS = frozenset({"source_instance", "host"})
# Characters. PostgreSQL refuses an index entry above 2704 bytes, and a character has up to four.
MAX_KEY = 512


class WorkKeyError(ValueError):
    """The event yields no usable key: a field is missing or it is too long
    (`work_key_unresolvable`)."""


def placeholders(fmt: str) -> list[str]:
    return [name for _, name, _, _ in string.Formatter().parse(fmt) if name is not None]


def render_work_key(fmt: str, fields: Mapping[str, str]) -> str:
    try:
        key = fmt.format_map(fields)
    except (LookupError, AttributeError, ValueError) as exc:
        raise WorkKeyError(f"work key not renderable: {exc}") from exc
    return _bounded(key)


def _bounded(key: str) -> str:
    if len(key) > MAX_KEY:
        raise WorkKeyError(f"work key has {len(key)} characters, at most {MAX_KEY} are allowed")
    return key


def work_key_issues(fmt: str, sources: Iterable[str]) -> list[str]:
    """Problems of a contract format against its bound sources (NVR-A009). Empty when valid."""
    names = placeholders(fmt)
    issues = [f"positional placeholder in {fmt!r}" for n in names if n == "" or n.isdigit()]
    if any(spec or conv for _, _, spec, conv in string.Formatter().parse(fmt)):
        issues.append(f"work key {fmt!r} has a format spec or conversion, fields are plain text")
    named = [n for n in names if n and not n.isdigit()]
    for source in sources:
        known = SOURCE_FIELDS.get(source, COMMON_FIELDS)
        issues += [f"{n!r} is not a field of source {source!r}" for n in named if n not in known]
    if not SOURCE_INSTANCE_FIELDS & set(named):
        issues.append(f"work key {fmt!r} lacks a source instance field (host or source_instance)")
    return issues


def manual_work_key(agent: str, key: str) -> str:
    return _bounded(f"{agent}:manual/{key}")


def manual_delivery_id(agent: str, idempotency_key: str) -> str:
    """The dedup key of a manual dispatch: one idempotency key counts once per agent."""
    identity = f"{agent}:{idempotency_key}"
    if len(identity) <= MAX_KEY:
        return identity
    return f"sha256:{hashlib.sha256(identity.encode('utf-8', 'replace')).hexdigest()}"


def event_fields(
    source: str, source_instance: str, payload: Mapping[str, object]
) -> dict[str, str]:
    """The work-key fields an event provides (SOURCE_FIELDS). Missing ones are left out."""
    fields = {"source": source, "source_instance": source_instance}
    if source == "schedule":
        fields["schedule"] = source_instance
    elif source == "github":
        fields["host"] = source_instance
        repo = _get(payload, "repository")
        if (owner := _get(_get(repo, "owner"), "login")) is not None:
            fields["owner"] = str(owner)
        if (name := _get(repo, "name")) is not None:
            fields["repo"] = str(name)
        numbers = [_get(_get(payload, k), "number") for k in ("issue", "pull_request")]
        number = next((n for n in [*numbers, _get(payload, "number")] if n is not None), None)
        if number is not None:
            fields["number"] = str(number)
    return fields


def _get(obj: object, key: str) -> object:
    return cast("Mapping[str, object]", obj).get(key) if isinstance(obj, Mapping) else None
