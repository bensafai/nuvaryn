"""The control API is public and semver-versioned: its OpenAPI document is committed."""

from __future__ import annotations

import json
from pathlib import Path

from nuvaryn.api.app import openapi_document

REPO = Path(__file__).resolve().parents[2]
TARGET = REPO / "schemas" / "control-api.openapi.json"


def test_committed_openapi_matches_the_generated_document() -> None:
    committed = json.loads(TARGET.read_text(encoding="utf-8"))
    assert committed == openapi_document(), "run: uv run python scripts/export_openapi.py"
    assert "/api/v1/approvals/{approval_id}/decision" in committed["paths"]
    assert "bearer" in json.dumps(committed["components"]["securitySchemes"]).lower()


def test_ci_checks_the_committed_document_for_breaking_changes() -> None:
    ci = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "oasdiff breaking" in ci
    assert "--fail-on ERR" in ci


_AUTH = {"401", "403", "422"}
EXPECTED = {
    ("get", "/api/v1/runs"): {"200"} | _AUTH,
    ("get", "/api/v1/runs/{run_id}"): {"200", "404"} | _AUTH,
    ("get", "/api/v1/approvals"): {"200"} | _AUTH,
    ("get", "/api/v1/approvals/{approval_id}"): {"200", "404"} | _AUTH,
    ("post", "/api/v1/approvals/{approval_id}/decision"): {"200", "404", "409", "500"} | _AUTH,
    ("post", "/api/v1/executions/{execution_id}/resolution"): {"200", "404", "409"} | _AUTH,
    ("post", "/api/v1/dispatch"): {"202"} | _AUTH,
    ("get", "/api/v1/events/{event_id}"): {"200", "404"} | _AUTH,
    # FastAPI declares 422 on every route with parameters, the webhook never answers it
    ("post", "/webhooks/{source}/{instance}"): {"202", "400", "401", "404", "413", "422", "503"},
}


def _schema(op: dict[str, object], status: str) -> str:
    content = op["responses"][status]["content"]  # type: ignore[index]
    return json.dumps(content["application/json"]["schema"])  # type: ignore[index]


def test_every_route_declares_its_real_status_codes_and_bodies() -> None:
    paths = openapi_document()["paths"]
    for (method, path), statuses in EXPECTED.items():
        op = paths[path][method]
        assert set(op["responses"]) == statuses, (method, path)
        errors = [st for st in statuses if st.startswith(("4", "5")) and st != "422"]
        body = "WebhookError" if path.startswith("/webhooks") else "ErrorBody"
        for status in errors:
            assert body in _schema(op, status), (method, path, status)
    for path in ("/api/v1/dispatch", "/webhooks/{source}/{instance}"):
        assert "Accepted" in _schema(paths[path]["post"], "202")
    assert "Page" in _schema(paths["/api/v1/runs"]["get"], "200")
    assert "ApprovalView" in _schema(
        paths["/api/v1/approvals/{approval_id}/decision"]["post"], "200"
    )
