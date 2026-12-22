"""GitHub read client: the only GitHub access an agent gets.

It holds the read-scoped credential and exposes reads only, so no tool built on it can write.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from nuvaryn.adapters.github.http import github_client
from nuvaryn.settings.models import Settings


@dataclass(frozen=True, slots=True)
class Issue:
    number: int
    title: str
    body: str
    state: str
    author: str
    labels: list[str]


@dataclass(frozen=True, slots=True)
class Comment:
    id: int
    body: str
    author: str
    url: str


class GitHubReadClient:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def _get(self, path: str, **params: str) -> Any:
        response = await self._client.get(path, params=params)
        response.raise_for_status()  # a 404 raises httpx.HTTPStatusError
        return response.json()

    async def _get_all(self, path: str, **params: str) -> list[Any]:
        """Every item of a list endpoint, 100 per page, following `Link: next`."""
        items: list[Any] = []
        response = await self._client.get(path, params={**params, "per_page": "100"})
        while True:
            response.raise_for_status()
            items += response.json()
            following = response.links.get("next", {}).get("url")
            if following is None:
                return items
            response = await self._client.get(following)

    async def labels(self, repo: str) -> list[str]:
        return [label["name"] for label in await self._get_all(f"/repos/{repo}/labels")]

    async def issue(self, repo: str, number: int) -> Issue:
        return _issue(await self._get(f"/repos/{repo}/issues/{number}"))

    async def open_issues(self, repo: str) -> list[Issue]:
        found = await self._get_all(f"/repos/{repo}/issues", state="open")
        return [_issue(i) for i in found if "pull_request" not in i]  # /issues lists PRs too

    async def comments(self, repo: str, number: int) -> list[Comment]:
        found = await self._get_all(f"/repos/{repo}/issues/{number}/comments")
        return [Comment(c["id"], c.get("body") or "", _author(c), c["html_url"]) for c in found]


def _author(data: dict[str, Any]) -> str:
    """The login, empty when GitHub sends `user: null` (nullable in its OpenAPI description)."""
    user = data["user"]
    return "" if user is None else user["login"]


def _issue(data: dict[str, Any]) -> Issue:
    return Issue(
        number=data["number"],
        title=data["title"],
        body=data.get("body") or "",
        state=data["state"],
        author=_author(data),
        labels=[label["name"] for label in data["labels"]],
    )


def read_clients(
    settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, GitHubReadClient]:
    """`github:<instance>` -> read client, for every instance with a read token."""
    return {
        f"github:{name}": GitHubReadClient(github_client(instance, token, transport=transport))
        for name, instance in settings.integrations.github.items()
        if (token := instance.read_token) is not None
    }
