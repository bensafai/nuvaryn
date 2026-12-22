"""Control API bearer tokens with scopes and an overlap window.

Every error of the control API uses the body `{"error": {"code", "message", "details"?}}`
.
"""

from __future__ import annotations

import hmac
import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from nuvaryn.settings.models import ApiToken
from nuvaryn.types import NotFound, storable_text

type Scope = Literal["read", "approve"]
_RANK: dict[str, int] = {"read": 0, "approve": 1}
_bearer = HTTPBearer(auto_error=False)


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] | None = None


class ErrorBody(BaseModel):
    """The body of every control-API error, for the OpenAPI document."""

    error: ErrorDetail


# FastAPI describes a status with the phrase of the running Python, and 3.13 renamed these two.
_RENAMED = {413: "Content Too Large", 422: "Unprocessable Content"}


def error_responses(
    *statuses: int, model: type[BaseModel] = ErrorBody
) -> dict[int | str, dict[str, Any]]:
    """OpenAPI `responses` entries declaring STATUSES with the error body."""
    return {
        status: {"model": model} | ({"description": _RENAMED[status]} if status in _RENAMED else {})
        for status in statuses
    }


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.details, self.headers = details, headers


def error_response(error: ApiError) -> JSONResponse:
    body: dict[str, Any] = {"code": error.code, "message": error.message}
    if error.details is not None:
        body["details"] = jsonable_encoder(error.details)
    return JSONResponse({"error": body}, status_code=error.status, headers=error.headers)


def install_error_handlers(app: FastAPI) -> None:
    async def api_error(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, ApiError)  # noqa: S101 - registered for ApiError only
        return error_response(exc)

    async def invalid(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, RequestValidationError)  # noqa: S101 - registered for it only
        # without the input: it may hold NaN or half a surrogate pair, which no response can carry
        errors = [{k: v for k, v in e.items() if k != "input"} for e in exc.errors()]
        text = json.dumps(errors, ensure_ascii=False, default=str)  # `ctx` may hold an exception
        details = {"errors": json.loads(storable_text(text))}
        return error_response(ApiError(422, "validation_error", "invalid request", details=details))

    async def not_found(_: Request, exc: Exception) -> JSONResponse:
        return error_response(ApiError(404, "not_found", f"not found: {exc}"))

    app.add_exception_handler(ApiError, api_error)
    app.add_exception_handler(NotFound, not_found)
    app.add_exception_handler(RequestValidationError, invalid)


class TokenAuth:
    def __init__(self, tokens: Mapping[str, ApiToken]) -> None:
        self._values: list[tuple[str, Scope, bytes]] = [
            (name, token.scope, value.get_secret_value().encode())
            for name, token in tokens.items()
            for value in token.values
        ]

    def identify(self, presented: str) -> tuple[str, Scope] | None:
        """The token name and scope for `presented`. Compares against every value, constant-time."""
        candidate = presented.encode()
        match: tuple[str, Scope] | None = None
        for name, scope, value in self._values:
            if hmac.compare_digest(value, candidate) and match is None:
                match = (name, scope)
        return match

    def require(self, scope: Scope) -> Callable[..., Awaitable[str]]:
        """A FastAPI dependency returning the token name, or raising 401/403 before the handler."""

        async def dependency(
            credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
        ) -> str:
            if credentials is None:
                raise ApiError(
                    401,
                    "unauthenticated",
                    "missing or malformed bearer token",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            match = self.identify(credentials.credentials)
            if match is None:
                raise ApiError(
                    401,
                    "invalid_token",
                    "unknown token",
                    headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
                )
            name, granted = match
            if _RANK[granted] < _RANK[scope]:
                raise ApiError(403, "insufficient_scope", f"requires scope {scope}")
            return name

        return dependency
