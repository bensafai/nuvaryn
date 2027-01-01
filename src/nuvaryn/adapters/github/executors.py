"""GitHub label and comment executors.

Labels are `idempotent`: adding a label the issue has changes nothing. The comment is
`reconcilable`: its body ends with a hidden marker holding the idempotency key, and reconcile
looks for that marker among the comments written by the write credential's own account, so a
marker quoted by anyone else never counts as applied.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Mapping
from typing import Any, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from nuvaryn.adapters.github.http import github_client
from nuvaryn.governance.ports import (
    Ambiguous,
    Applied,
    ExecutionContext,
    NotApplied,
    PermanentFailure,
    PreconditionResult,
    ReconcileResult,
    RetryableFailure,
    SendResult,
    Success,
    Undetermined,
)
from nuvaryn.settings.models import Settings

REPO = r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"
_MAX_WAIT_S = 3600.0  # GitHub's rate limit windows are at most one hour
MAX_COMMENT = 4000  # well below GitHub's 65536, leaves room for the marker


def marker(idempotency_key: str) -> str:
    """An HTML comment: invisible in rendered markdown, kept in the stored body."""
    return f"<!-- nuvaryn:idempotency-key:{idempotency_key} -->"


class _Params(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(pattern=REPO)
    number: int = Field(gt=0)
    instance: str = "github.com"


class LabelParams(_Params):
    labels: list[str] = Field(min_length=1, max_length=20)


class CommentParams(_Params):
    body: str = Field(min_length=1, max_length=MAX_COMMENT)


def _names(items: list[dict[str, Any]] | None) -> set[str]:
    return {str(item["name"]) for item in items or []}


class _Unreadable(Exception):
    """A read the executor needs failed, so the external state is unknown."""

    def __init__(self, error: str, retry_after_s: float | None = None) -> None:
        super().__init__(error)
        self.retry_after_s = retry_after_s


def _unreadable(response: httpx.Response) -> _Unreadable:
    return _Unreadable(f"github {response.status_code}", _rate_limit_wait(response))


def _rate_limit_wait(response: httpx.Response) -> float | None:
    """Seconds to wait when GitHub refused for a rate limit, None for any other answer.

    Primary and secondary limits both answer 403 or 429. Order and the one-minute default follow
    docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api.
    """
    if response.status_code not in (403, 429):
        return None
    headers = response.headers
    if (after := headers.get("retry-after", "")).isdecimal():
        return min(float(after), _MAX_WAIT_S)
    exhausted = headers.get("x-ratelimit-remaining") == "0"
    if exhausted and (reset := headers.get("x-ratelimit-reset", "")).isdecimal():
        return min(max(float(reset) - time.time(), 0), _MAX_WAIT_S)
    if exhausted or response.status_code == 429 or "rate limit" in response.text.lower():
        return 60
    return None


def _send_result(response: httpx.Response) -> SendResult | None:
    """None on success. 5xx may have applied the write, so it is ambiguous."""
    status = response.status_code
    if status < 300:
        return None
    error = f"github {status}: {response.text}"  # shortened once its secrets are removed
    if (wait_s := _rate_limit_wait(response)) is not None:
        return RetryableFailure(error, wait_s)
    if status >= 500:
        return Ambiguous(error)
    return PermanentFailure(error)


def _transport_result(exc: httpx.TransportError) -> SendResult:
    # A failed connect never reached GitHub; anything later may have applied the write.
    if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
        return RetryableFailure(f"github unreachable: {exc!r}")
    return Ambiguous(f"github response lost: {exc!r}")


class _GitHubExecutor[P: _Params]:
    action_type: str
    params_type: type[P]

    def __init__(self, clients: Mapping[str, httpx.AsyncClient]) -> None:
        self._clients = dict(clients)  # instance -> client with the write credential

    @classmethod
    def from_settings(
        cls, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> Self:
        timeout = settings.executor.call_timeout_s
        return cls(
            {
                name: github_client(instance, token, transport=transport, timeout_s=timeout)
                for name, instance in settings.integrations.github.items()
                if (token := instance.write_token) is not None
            }
        )

    def _parse(self, params: Mapping[str, object]) -> P | str:
        try:
            parsed = self.params_type.model_validate(dict(params))
        except ValidationError as exc:
            return f"invalid params: {exc.errors(include_input=False)}"
        if parsed.instance not in self._clients:
            return f"no write credential for github instance {parsed.instance!r}"
        return parsed

    async def _get(self, p: P, path: str) -> Any:
        try:
            response = await self._clients[p.instance].get(path)
        except httpx.TransportError as exc:
            raise _Unreadable(repr(exc)) from exc
        if response.status_code == 404:
            return None
        if response.status_code >= 300:
            raise _unreadable(response)
        return response.json()

    async def check_preconditions(
        self, params: Mapping[str, object], ctx: ExecutionContext
    ) -> PreconditionResult | RetryableFailure:
        p = self._parse(params)
        if isinstance(p, str):
            return PreconditionResult(ok=False, reason=p)
        try:
            issue = await self._get(p, f"/repos/{p.repo}/issues/{p.number}")
            if issue is None:
                return PreconditionResult(ok=False, reason=f"{p.repo}#{p.number} not found")
            if issue["state"] != "open":
                return PreconditionResult(ok=False, reason=f"{p.repo}#{p.number} is closed")
            return await self._more_preconditions(p)
        except _Unreadable as exc:
            return RetryableFailure(f"preconditions unreadable: {exc}", exc.retry_after_s)

    async def _more_preconditions(self, p: P) -> PreconditionResult:
        return PreconditionResult(ok=True)

    async def _pages(self, p: P, path: str) -> AsyncIterator[dict[str, Any]]:
        """Every item of a list endpoint, 100 per page, following `Link: next`."""
        client = self._clients[p.instance]
        url: str | None = f"{path}?per_page=100"
        while url is not None:
            try:
                response = await client.get(url)
            except httpx.TransportError as exc:
                raise _Unreadable(repr(exc)) from exc
            if response.status_code >= 300:
                raise _unreadable(response)
            for item in response.json():
                yield item
            url = response.links.get("next", {}).get("url")

    async def _post(self, p: P, path: str, body: dict[str, Any]) -> httpx.Response | SendResult:
        try:
            response = await self._clients[p.instance].post(path, json=body)
        except httpx.TransportError as exc:
            return _transport_result(exc)
        return _send_result(response) or response


class GitHubLabelExecutor(_GitHubExecutor[LabelParams]):
    action_type = "github_labels"
    params_type = LabelParams

    async def _more_preconditions(self, p: LabelParams) -> PreconditionResult:
        existing = {label["name"] async for label in self._pages(p, f"/repos/{p.repo}/labels")}
        unknown = sorted(set(p.labels) - existing)
        if unknown:
            return PreconditionResult(ok=False, reason=f"unknown label(s) {unknown} in {p.repo}")
        return PreconditionResult(ok=True)

    async def send(self, params: Mapping[str, object], ctx: ExecutionContext) -> SendResult:
        p = self._parse(params)
        if isinstance(p, str):
            return PermanentFailure(p)
        path = f"/repos/{p.repo}/issues/{p.number}/labels"
        sent = await self._post(p, path, {"labels": p.labels})
        if not isinstance(sent, httpx.Response):
            return sent
        return Success(external_ref=f"{p.instance}/{p.repo}#{p.number}:labels")

    async def reconcile(
        self, params: Mapping[str, object], ctx: ExecutionContext
    ) -> ReconcileResult:
        p = self._parse(params)
        if isinstance(p, str):
            return Undetermined(p)
        try:
            issue = await self._get(p, f"/repos/{p.repo}/issues/{p.number}")
        except _Unreadable as exc:
            return Undetermined(str(exc), exc.retry_after_s)
        present = _names(issue["labels"] if issue else None)
        if set(p.labels) <= present:
            return Applied(f"{p.instance}/{p.repo}#{p.number}:labels")
        return NotApplied()


class GitHubCommentExecutor(_GitHubExecutor[CommentParams]):
    action_type = "github_comment"
    params_type = CommentParams

    def __init__(self, clients: Mapping[str, httpx.AsyncClient]) -> None:
        super().__init__(clients)
        self._logins: dict[str, str] = {}  # instance -> login of the write credential

    async def send(self, params: Mapping[str, object], ctx: ExecutionContext) -> SendResult:
        p = self._parse(params)
        if isinstance(p, str):
            return PermanentFailure(p)
        body = f"{p.body}\n\n{marker(ctx.idempotency_key)}"
        path = f"/repos/{p.repo}/issues/{p.number}/comments"
        sent = await self._post(p, path, {"body": body})
        if not isinstance(sent, httpx.Response):
            return sent
        return Success(external_ref=sent.json()["html_url"])

    async def reconcile(
        self, params: Mapping[str, object], ctx: ExecutionContext
    ) -> ReconcileResult:
        p = self._parse(params)
        if isinstance(p, str):
            return Undetermined(p)
        wanted = marker(ctx.idempotency_key)
        try:
            login = await self._login(p)
            async for comment in self._pages(p, f"/repos/{p.repo}/issues/{p.number}/comments"):
                user = comment["user"]  # nullable
                own = user is not None and user["login"] == login
                if own and wanted in (comment.get("body") or ""):
                    return Applied(comment["html_url"])
        except _Unreadable as exc:
            return Undetermined(str(exc), exc.retry_after_s)
        return NotApplied()

    async def _login(self, p: CommentParams) -> str:
        if p.instance not in self._logins:
            user = await self._get(p, "/user")
            if user is None:
                raise _Unreadable("github /user not found")
            self._logins[p.instance] = user["login"]
        return self._logins[p.instance]
