"""Nuvaryn public API."""

import sys

# Before any import: submodules use 3.12-only syntax and would fail with a SyntaxError.
if sys.version_info < (3, 12):  # noqa: UP036  # deliberate: requires-python is bypassable
    have = ".".join(map(str, sys.version_info[:3]))
    sys.stderr.write(
        f"nuvaryn needs Python >= 3.12, this is {have}. Install it with: uv python install 3.12\n"
    )
    raise SystemExit(4)  # the preflight exit code

from nuvaryn import hooks
from nuvaryn.agents.contract import ActionType, AgentContract, Plan

__all__ = ["ActionType", "AgentContract", "Plan", "hooks"]
