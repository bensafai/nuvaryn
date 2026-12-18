"""Canonical JSON and the plan hash."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from decimal import Decimal


def _default(value: object) -> str:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"NaN or Infinity is not canonical JSON: {value}")
        return str(value.normalize())
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def canonical_json(data: object) -> str:
    """UTF-8, sorted keys, no whitespace, no NaN/Infinity, Decimal as its normalized string."""
    return json.dumps(
        data,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=_default,
    )


def plan_hash(schema_version: str, actions: Sequence[Mapping[str, object]]) -> str:
    """`sha256:` over schema version and each action's type and params, in plan order."""
    body = {
        "schema_version": schema_version,
        "actions": [{"type": a["type"], "params": a["params"]} for a in actions],
    }
    return "sha256:" + hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()
