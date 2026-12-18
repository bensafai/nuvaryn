"""Write the Agent Contract JSON Schema to `schemas/`.

Usage: uv run python scripts/export_agent_schema.py
A unit test fails when the committed file drifts from the model.
"""

from __future__ import annotations

import json
from pathlib import Path

from nuvaryn.agents.contract import contract_json_schema

TARGET = Path(__file__).resolve().parents[1] / "schemas" / "agent-contract.schema.json"

if __name__ == "__main__":
    TARGET.write_text(json.dumps(contract_json_schema(), indent=2) + "\n", encoding="utf-8")
    print(TARGET)
