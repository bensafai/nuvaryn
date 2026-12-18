"""Fail when branch coverage is below the per-path thresholds.

Domain code (`src/nuvaryn/**/domain/**`) needs >= 90%, all other source >= 80%. The metric is
coverage.py's branch-mode percentage: (covered lines + covered branches) / (statements + branches).

Usage: python scripts/check_coverage.py [coverage.json]
"""

from __future__ import annotations

import json
import sys
from pathlib import PurePosixPath
from typing import Any

THRESHOLDS = {"domain": 90.0, "other": 80.0}


def group_of(path: str) -> str:
    parts = PurePosixPath(path.replace("\\", "/")).parts
    return "domain" if "domain" in parts else "other"


def percentages(report: dict[str, Any]) -> dict[str, float]:
    hit = {"domain": 0, "other": 0}
    total = {"domain": 0, "other": 0}
    for path, data in report["files"].items():
        s = data["summary"]
        g = group_of(path)
        hit[g] += s["covered_lines"] + s.get("covered_branches", 0)
        total[g] += s["num_statements"] + s.get("num_branches", 0)
    return {g: 100.0 * hit[g] / total[g] if total[g] else 100.0 for g in total}


def failures(report: dict[str, Any]) -> list[str]:
    return [
        f"{g} coverage {pct:.1f}% < {THRESHOLDS[g]:.0f}%"
        for g, pct in percentages(report).items()
        if pct < THRESHOLDS[g]
    ]


def main(argv: list[str]) -> int:
    path = argv[1] if len(argv) > 1 else "coverage.json"
    with open(path, encoding="utf-8") as f:
        report = json.load(f)
    for g, pct in percentages(report).items():
        print(f"{g}: {pct:.1f}% (threshold {THRESHOLDS[g]:.0f}%)")
    errors = failures(report)
    for e in errors:
        print(f"FAIL: {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
