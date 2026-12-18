"""FastAPI factory: health probes, the webhook router and the control API."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import create_async_engine

from nuvaryn.adapters.ledger.repo import SqlEventInbox, SqlLedger
from nuvaryn.api.auth import install_error_handlers
from nuvaryn.api.control import control_router
from nuvaryn.api.webhooks import webhook_router
from nuvaryn.orchestration.ports import Clock
from nuvaryn.runtime.clock import SystemClock
from nuvaryn.settings.models import Settings

API_VERSION = "1.0.0"  # semver of the control API, separate from the package


def create_app(settings: Settings, ledger: SqlLedger, clock: Clock) -> FastAPI:
    app = FastAPI(title="nuvaryn", version=API_VERSION)
    install_error_handlers(app)
    inbox = SqlEventInbox(ledger, clock)
    app.include_router(
        webhook_router(settings.ingestion, inbox, clock, settings.api.max_body_bytes)
    )
    app.include_router(control_router(settings, ledger, clock))

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        try:
            pending = await ledger.pending_migrations()
        except Exception:  # an unreachable ledger means "not ready", not a crash
            return JSONResponse({"status": "ledger_unreachable"}, status_code=503)
        if pending:
            return JSONResponse({"status": "pending_migrations"}, status_code=503)
        return JSONResponse({"status": "ready"})

    return app


def openapi_document() -> dict[str, Any]:
    """The OpenAPI document of the app; independent of settings values and never connects."""
    settings = Settings.model_validate({"budget": {"daily_cap_usd": "1"}})
    ledger = SqlLedger(create_async_engine("sqlite+aiosqlite://"), SystemClock())
    return create_app(settings, ledger, SystemClock()).openapi()
