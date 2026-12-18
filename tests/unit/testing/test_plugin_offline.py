"""Live-test double opt-in of the pytest plugin (hooks-and-test-plugin.md).

Inspects only the two flags, never sends a model request.
"""

from __future__ import annotations

import pytest

TESTS = """
import pydantic_ai.models as m
import pytest


def test_unmarked(nuvaryn_settings):
    assert m.ALLOW_MODEL_REQUESTS is False
    assert nuvaryn_settings.models.offline is True


@pytest.mark.nuvaryn_live
def test_live(nuvaryn_settings):
    assert m.ALLOW_MODEL_REQUESTS is True
    assert nuvaryn_settings.models.offline is False


@pytest.mark.nuvaryn_live
def test_live_failing(nuvaryn_settings):
    raise AssertionError("boom")


def test_unmarked_after_failure(nuvaryn_settings):
    assert m.ALLOW_MODEL_REQUESTS is False
    assert nuvaryn_settings.models.offline is True
"""


def test_without_option_live_tests_are_skipped(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(TESTS)
    result = pytester.runpytest_subprocess("-rs", "-p", "no:cacheprovider")
    result.assert_outcomes(passed=2, skipped=2)
    result.stdout.fnmatch_lines(["*live test: run with --nuvaryn-live*"])


def test_with_option_only_marked_tests_go_live(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(TESTS)
    result = pytester.runpytest_subprocess("--nuvaryn-live", "-p", "no:cacheprovider")
    result.assert_outcomes(passed=3, failed=1)
