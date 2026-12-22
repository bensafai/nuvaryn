"""Work-key rendering and the source-instance rule."""

from __future__ import annotations

import pytest

from nuvaryn.ingestion.domain.work_keys import (
    WorkKeyError,
    manual_work_key,
    render_work_key,
    work_key_issues,
)

TRIAGE = "triage:{host}/{owner}/{repo}#{number}"


def test_renders_from_the_contract_format() -> None:
    fields = {"host": "github.com", "owner": "o", "repo": "r", "number": "123"}
    assert render_work_key(TRIAGE, fields) == "triage:github.com/o/r#123"


def test_missing_field_is_unresolvable() -> None:
    with pytest.raises(WorkKeyError, match="number"):
        render_work_key(TRIAGE, {"host": "github.com", "owner": "o", "repo": "r"})


def test_a_format_the_value_does_not_support_is_unresolvable() -> None:
    with pytest.raises(WorkKeyError, match="format"):
        render_work_key("{host}#{number:d}", {"host": "github.com", "number": "1"})


def test_valid_formats_have_no_issues() -> None:
    assert work_key_issues(TRIAGE, ["github"]) == []
    assert work_key_issues("nightly:{source_instance}/{schedule}", ["schedule"]) == []


@pytest.mark.parametrize(
    ("fmt", "sources", "fragment"),
    [
        ("triage:{owner}/{repo}#{number}", ["github"], "source instance"),
        ("triage:{host}/{colour}", ["github"], "colour"),
        ("nightly:{host}", ["schedule"], "host"),
        ("x:{host}/{}", ["github"], "positional"),
        ("x:{host.name}", ["github"], "host.name"),
        ("x:{host}/{schedule}", ["github", "schedule"], "schedule"),
        ("x:{host}#{number:d}", ["github"], "format"),
        ("x:{host!r}", ["github"], "format"),
    ],
)
def test_invalid_formats_are_reported(fmt: str, sources: list[str], fragment: str) -> None:
    issues = work_key_issues(fmt, sources)
    assert any(fragment in issue for issue in issues), issues


def test_manual_dispatch_key_contains_the_source_instance() -> None:
    assert manual_work_key("triage", "abc") == "triage:manual/abc"
