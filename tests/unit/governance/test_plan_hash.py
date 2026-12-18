"""Plan hash over canonical JSON."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal

import pytest

from nuvaryn.governance.domain.plan_hash import canonical_json, plan_hash

ACTIONS: list[dict[str, object]] = [{"type": "label", "params": {"name": "bug", "issue": 7}}]


def test_canonical_json_sorts_keys_without_whitespace_and_keeps_unicode() -> None:
    assert canonical_json({"b": 1, "a": ["ä", 2]}) == '{"a":["ä",2],"b":1}'


def test_canonical_json_is_stable_over_key_order() -> None:
    assert canonical_json({"x": {"b": 1, "a": 2}, "y": 3}) == canonical_json(
        {"y": 3, "x": {"a": 2, "b": 1}}
    )


def test_canonical_json_renders_floats_and_decimals_stably() -> None:
    assert canonical_json({"v": 1.10}) == canonical_json({"v": 1.1})
    assert canonical_json({"v": Decimal("1.50")}) == canonical_json({"v": Decimal("1.5")})
    assert canonical_json({"v": Decimal("1.50")}) == '{"v":"1.5"}'


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), Decimal("NaN")])
def test_canonical_json_refuses_nan_and_infinity(bad: object) -> None:
    with pytest.raises(ValueError, match=r"finite|NaN|Out of range"):
        canonical_json({"v": bad})


def test_plan_hash_is_sha256_over_schema_version_and_actions() -> None:
    body = json.dumps(
        {"actions": ACTIONS, "schema_version": "1"},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )

    assert plan_hash("1", ACTIONS) == "sha256:" + hashlib.sha256(body.encode()).hexdigest()


def test_plan_hash_covers_version_actions_order_and_parameters() -> None:
    other: list[dict[str, object]] = [{"type": "close", "params": {}}]
    base = plan_hash("1", ACTIONS)

    assert plan_hash("2", ACTIONS) != base
    assert plan_hash("1", [{"type": "label", "params": {"name": "bug", "issue": 8}}]) != base
    assert plan_hash("1", [*ACTIONS, *other]) != plan_hash("1", [*other, *ACTIONS])


def test_plan_hash_ignores_fields_other_than_type_and_params() -> None:
    noisy = [{"type": "label", "params": {"issue": 7, "name": "bug"}, "why": "reason"}]

    assert plan_hash("1", noisy) == plan_hash("1", ACTIONS)
