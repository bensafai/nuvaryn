import importlib.util
from pathlib import Path
from typing import Any

_spec = importlib.util.spec_from_file_location(
    "check_coverage", Path(__file__).resolve().parents[3] / "scripts" / "check_coverage.py"
)
assert _spec
assert _spec.loader
cc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cc)


def _file(lines: int, covered: int, branches: int = 0, covered_br: int = 0) -> dict[str, Any]:
    return {
        "summary": {
            "num_statements": lines,
            "covered_lines": covered,
            "num_branches": branches,
            "covered_branches": covered_br,
        }
    }


def test_domain_below_90_fails_other_at_80_passes() -> None:
    report = {
        "files": {
            "src/nuvaryn/orchestration/domain/budget.py": _file(10, 8, 10, 9),  # 85%
            "src\\nuvaryn\\adapters\\ledger\\repo.py": _file(10, 8),  # 80%
        }
    }
    assert cc.failures(report) == ["domain coverage 85.0% < 90%"]


def test_empty_groups_pass() -> None:
    assert cc.failures({"files": {}}) == []
