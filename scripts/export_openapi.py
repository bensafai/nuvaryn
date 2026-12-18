"""Write the control API OpenAPI document to `schemas/`.

Usage: uv run python scripts/export_openapi.py
A contract test fails when the committed file drifts from the app; CI runs oasdiff against it.
"""

from __future__ import annotations

import json
from pathlib import Path

from nuvaryn.api.app import openapi_document

TARGET = Path(__file__).resolve().parents[1] / "schemas" / "control-api.openapi.json"

if __name__ == "__main__":
    TARGET.write_text(
        json.dumps(openapi_document(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(TARGET)
