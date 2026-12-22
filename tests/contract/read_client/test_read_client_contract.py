"""Shared `ReadClient` contract suite.

Parametrized over the GitHub read client built directly and the one the runtime builds from
settings for the github-triage example, both against the fake GitHub server.
"""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from contract.executor.suite import ctx
from nuvaryn.adapters.github.executors import GitHubCommentExecutor
from nuvaryn.adapters.github.read_client import Comment, GitHubReadClient, read_clients
from nuvaryn.settings import Settings, load_settings
from nuvaryn.testing.github import FakeGitHub, FakeIssue

READS = {"labels", "issue", "open_issues", "comments"}


@pytest.fixture
def github() -> FakeGitHub:
    fake = FakeGitHub()
    fake.repo("o/r", ["bug", "docs"], [FakeIssue(1, "Crash", labels=["bug"]), FakeIssue(2, "Old")])
    return fake


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    (tmp_path / "nuvaryn.toml").write_text('[budget]\ndaily_cap_usd = "5"\n')
    tokens = '{"github.com": {"read_token": "read-token", "write_token": "write-token"}}'
    return load_settings(tmp_path, env={"NUVARYN_INTEGRATIONS__GITHUB": tokens}).settings


@pytest.fixture(params=["direct", "from_settings"])
def client(request: pytest.FixtureRequest, github: FakeGitHub, settings: Settings) -> object:
    if request.param == "direct":
        return GitHubReadClient(github.client("read-token"))
    return read_clients(settings, transport=github.transport)["github:github.com"]


def test_no_write_method_is_exposed(client: GitHubReadClient) -> None:
    public = {
        name
        for name, member in inspect.getmembers(client)
        if not name.startswith("_") and callable(member)
    }

    assert public == READS


async def test_reads_use_the_read_credential_and_only_get(
    client: GitHubReadClient, github: FakeGitHub
) -> None:
    await client.labels("o/r")
    await client.issue("o/r", 1)
    await client.open_issues("o/r")
    await client.comments("o/r", 1)

    assert {(method, token) for method, _, token in github.requests} == {("GET", "read-token")}


async def test_reads_return_current_state(client: GitHubReadClient, github: FakeGitHub) -> None:
    before = await client.issue("o/r", 1)
    github.issues["o/r"][1].labels.append("docs")
    github.issues["o/r"][1].state = "closed"
    github.labels["o/r"].append("triaged")
    github.comments[("o/r", 1)] = [
        {"id": 1, "body": "hi", "html_url": "u", "user": {"login": "octocat"}}
    ]

    after = await client.issue("o/r", 1)

    assert (before.state, before.labels) == ("open", ["bug"])
    assert (after.state, after.labels) == ("closed", ["bug", "docs"])
    assert await client.labels("o/r") == ["bug", "docs", "triaged"]
    assert [i.number for i in await client.open_issues("o/r")] == [2]
    assert [(c.author, c.body) for c in await client.comments("o/r", 1)] == [("octocat", "hi")]


async def test_the_executor_uses_the_write_credential(
    settings: Settings, github: FakeGitHub
) -> None:
    executor = GitHubCommentExecutor.from_settings(settings, transport=github.transport)
    params = {"repo": "o/r", "number": 1, "body": "hello"}

    await executor.send(params, ctx())

    assert [token for _, token in github.posts("comments")] == ["write-token"]


async def test_lists_follow_every_page_and_issues_exclude_pull_requests(
    client: GitHubReadClient, github: FakeGitHub
) -> None:
    labels = [f"l{n}" for n in range(150)]
    issues = [FakeIssue(n, f"t{n}", pull_request=n % 2 == 0) for n in range(1, 251)]
    github.repo("o/big", labels, issues)
    github.comments[("o/big", 1)] = [
        {"id": n, "body": "b", "html_url": "u", "user": {"login": "x"}} for n in range(130)
    ]

    assert await client.labels("o/big") == labels
    assert [i.number for i in await client.open_issues("o/big")] == list(range(1, 251, 2))
    assert len(await client.comments("o/big", 1)) == 130
    # 100 per page: 2 label pages, 3 issue pages, 2 comment pages.
    assert len([p for m, p, _ in github.requests if m == "GET"]) == 7


async def test_a_comment_without_a_user_has_an_empty_author(
    client: GitHubReadClient, github: FakeGitHub
) -> None:
    github.comments[("o/r", 1)] = [{"id": 9, "html_url": "u", "user": None}]

    assert await client.comments("o/r", 1) == [Comment(9, "", "", "u")]
