"""In-memory fake of the GitHub REST endpoints the GitHub adapter uses.

Served through `httpx.MockTransport`, so adapters run their real HTTP code without a network.
Read tokens may only GET, write tokens may also POST, which lets tests assert which credential
each side used. `lose_response` applies a write and then drops its response,
modelling a crash after the send.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

API = "https://api.github.com"
_ROUTE = re.compile(r"^/repos/(?P<repo>[^/]+/[^/]+)/(?P<rest>.*)$")


@dataclass
class FakeIssue:
    number: int
    title: str
    body: str = ""
    state: str = "open"
    author: str = "octocat"
    labels: list[str] = field(default_factory=list[str])
    pull_request: bool = False  # GitHub lists pull requests under /issues too


@dataclass
class FakeGitHub:
    read_tokens: set[str] = field(default_factory=lambda: {"read-token"})
    write_tokens: set[str] = field(default_factory=lambda: {"write-token"})
    labels: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    issues: dict[str, dict[int, FakeIssue]] = field(default_factory=dict[str, dict[int, FakeIssue]])
    comments: dict[tuple[str, int], list[dict[str, Any]]] = field(
        default_factory=dict[tuple[str, int], list[dict[str, Any]]]
    )
    requests: list[tuple[str, str, str]] = field(default_factory=list[tuple[str, str, str]])
    statuses: list[int] = field(default_factory=list[int])  # forced answers for the next requests
    lose_response: set[str] = field(default_factory=set[str])  # "labels" or "comments", once
    bot: str = "nuvaryn-bot"

    def repo(self, name: str, labels: list[str], issues: list[FakeIssue]) -> None:
        self.labels[name] = list(labels)
        self.issues[name] = {i.number: i for i in issues}

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def client(self, token: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self.transport,
            base_url=API,
            headers={"Authorization": f"Bearer {token}"},
        )

    def posts(self, kind: str) -> list[tuple[str, str]]:
        """(path, token) of every POST to `kind` ("labels" or "comments")."""
        return [(p, t) for m, p, t in self.requests if m == "POST" and p.endswith(f"/{kind}")]

    def _handle(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        path = request.url.path
        self.requests.append((request.method, path, token))
        if self.statuses:
            return httpx.Response(self.statuses.pop(0), json={"message": "forced"})
        reads = self.read_tokens | self.write_tokens
        allowed = reads if request.method == "GET" else self.write_tokens
        if token not in allowed:
            return httpx.Response(403, json={"message": "token lacks the scope"})
        if path == "/user":
            return httpx.Response(200, json={"login": self.bot})
        match = _ROUTE.match(path)
        if match is None or match["repo"] not in self.labels:
            return httpx.Response(404, json={"message": "Not Found"})
        repo, rest = match["repo"], match["rest"]
        if request.method == "GET":
            return self._get(repo, rest, request)
        return self._post(repo, rest, json.loads(request.content or b"{}"))

    def _issue(self, repo: str, number: str) -> FakeIssue | None:
        return self.issues[repo].get(int(number)) if number.isdigit() else None

    def _get(self, repo: str, rest: str, request: httpx.Request) -> httpx.Response:
        if rest == "labels":
            return _page(request, [{"name": n} for n in self.labels[repo]])
        if rest == "issues":
            state = request.url.params.get("state", "open")
            found = [i for i in self.issues[repo].values() if state in ("all", i.state)]
            return _page(request, [_issue_json(i) for i in found])
        parts = rest.split("/")
        issue = self._issue(repo, parts[1]) if len(parts) >= 2 and parts[0] == "issues" else None
        if issue is None:
            return httpx.Response(404, json={"message": "Not Found"})
        if len(parts) == 2:
            return httpx.Response(200, json=_issue_json(issue))
        if parts[2:] == ["comments"]:
            return _page(request, self.comments.get((repo, issue.number), []))
        return httpx.Response(404, json={"message": "Not Found"})

    def _post(self, repo: str, rest: str, body: dict[str, Any]) -> httpx.Response:
        parts = rest.split("/")
        issue = self._issue(repo, parts[1]) if len(parts) == 3 and parts[0] == "issues" else None
        if issue is None:
            return httpx.Response(404, json={"message": "Not Found"})
        kind = parts[2]
        if kind == "labels":
            unknown = [n for n in body.get("labels", []) if n not in self.labels[repo]]
            if unknown:
                return httpx.Response(422, json={"message": f"unknown labels {unknown}"})
            issue.labels += [n for n in body["labels"] if n not in issue.labels]
            answer = httpx.Response(200, json=[{"name": n} for n in issue.labels])
        elif kind == "comments":
            thread = self.comments.setdefault((repo, issue.number), [])
            comment_id = sum(len(c) for c in self.comments.values())
            url = f"https://github.com/{repo}/issues/{issue.number}#issuecomment-{comment_id}"
            comment = {"id": comment_id, "body": body["body"], "html_url": url}
            thread.append(comment | {"user": {"login": self.bot}})
            answer = httpx.Response(201, json=comment)
        else:
            return httpx.Response(404, json={"message": "Not Found"})
        if kind in self.lose_response:
            self.lose_response.discard(kind)
            raise httpx.ReadTimeout("response lost after the write was applied")
        return answer


def _page(request: httpx.Request, items: list[dict[str, Any]]) -> httpx.Response:
    """One page as GitHub serves lists: `per_page` (default 30, max 100), `page`, `Link: next`."""
    per_page = min(int(request.url.params.get("per_page", "30")), 100)
    page = int(request.url.params.get("page", "1"))
    chunk = items[(page - 1) * per_page : page * per_page]
    headers: dict[str, str] = {}
    if page * per_page < len(items):
        following = request.url.copy_merge_params({"page": str(page + 1)})
        headers["Link"] = f'<{following}>; rel="next"'
    return httpx.Response(200, json=chunk, headers=headers)


def _issue_json(issue: FakeIssue) -> dict[str, Any]:
    pull = {"pull_request": {"url": f"{API}/pulls/{issue.number}"}} if issue.pull_request else {}
    return pull | {
        "number": issue.number,
        "title": issue.title,
        "body": issue.body,
        "state": issue.state,
        "user": {"login": issue.author},
        "labels": [{"name": n} for n in issue.labels],
    }
