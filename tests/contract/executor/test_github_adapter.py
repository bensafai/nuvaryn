"""`ExecutorAdapter` contract suite run against the GitHub executors over a fake GitHub [1.4].

Labels are `idempotent` (adding a present label changes nothing), the comment is `reconcilable`:
its body carries a hidden idempotency-key marker that reconcile looks for.
"""

# pyright: reportUnusedImport=false
from __future__ import annotations

import time

import httpx
import pytest

from contract.executor.suite import (  # noqa: F401
    Case,
    test_adapter_names_its_action_type,
    test_preconditions_are_evaluated,
    test_reconcile_is_scoped_to_the_idempotency_key,
    test_reconcile_tells_applied_from_not_applied,
    test_send_reports_success_with_an_external_ref,
)
from contract.executor.suite import ctx as _ctx
from nuvaryn.adapters.github.executors import (
    GitHubCommentExecutor,
    GitHubLabelExecutor,
    marker,
)
from nuvaryn.governance.ports import (
    Ambiguous,
    Applied,
    PermanentFailure,
    PreconditionResult,
    RetryableFailure,
    Success,
    Undetermined,
)
from nuvaryn.testing.github import FakeGitHub, FakeIssue

LABELS = {"repo": "o/r", "number": 1, "labels": ["bug"]}
COMMENT = {"repo": "o/r", "number": 1, "body": "Looks like a duplicate of #2."}


@pytest.fixture
def github() -> FakeGitHub:
    fake = FakeGitHub()
    fake.repo("o/r", ["bug", "docs"], [FakeIssue(1, "Crash"), FakeIssue(2, "Old", state="closed")])
    return fake


def _clients(github: FakeGitHub) -> dict[str, httpx.AsyncClient]:
    return {"github.com": github.client("write-token")}


@pytest.fixture(params=["labels", "comment"])
def case(request: pytest.FixtureRequest, github: FakeGitHub) -> Case:
    if request.param == "labels":
        return Case(GitHubLabelExecutor(_clients(github)), LABELS)
    return Case(GitHubCommentExecutor(_clients(github)), COMMENT)


@pytest.fixture
def reconcilable(github: FakeGitHub) -> Case:
    return Case(GitHubCommentExecutor(_clients(github)), COMMENT)


# GitHub-specific.


async def test_writes_use_the_write_credential(github: FakeGitHub) -> None:
    await GitHubLabelExecutor(_clients(github)).send(LABELS, _ctx())
    await GitHubCommentExecutor(_clients(github)).send(COMMENT, _ctx())

    assert [t for _, t in github.posts("labels") + github.posts("comments")] == ["write-token"] * 2


async def test_adding_labels_twice_has_one_effect(github: FakeGitHub) -> None:
    labels = GitHubLabelExecutor(_clients(github))

    first = await labels.send(LABELS, _ctx())
    second = await labels.send(LABELS, _ctx(attempt_no=2))

    assert isinstance(first, Success)
    assert isinstance(second, Success)
    assert github.issues["o/r"][1].labels == ["bug"]


async def test_the_comment_carries_the_hidden_marker(github: FakeGitHub) -> None:
    await GitHubCommentExecutor(_clients(github)).send(COMMENT, _ctx("a" * 32))

    (posted,) = github.comments[("o/r", 1)]
    assert posted["body"].startswith(COMMENT["body"])
    assert marker("a" * 32) in posted["body"]
    assert marker("a" * 32).startswith("<!--")  # hidden in rendered markdown


async def test_a_lost_comment_response_is_ambiguous_and_reconciles_as_applied(
    github: FakeGitHub,
) -> None:
    comment = GitHubCommentExecutor(_clients(github))
    github.lose_response.add("comments")

    sent = await comment.send(COMMENT, _ctx("a" * 32))
    reconciled = await comment.reconcile(COMMENT, _ctx("a" * 32, attempt_no=2))

    assert isinstance(sent, Ambiguous)
    assert isinstance(reconciled, Applied)
    assert reconciled.ref == github.comments[("o/r", 1)][0]["html_url"]


async def test_reconcile_ignores_a_marker_quoted_by_someone_else(github: FakeGitHub) -> None:
    github.comments[("o/r", 1)] = [
        {"id": 9, "body": marker("a" * 32), "html_url": "u", "user": {"login": "mallory"}}
    ]

    result = await GitHubCommentExecutor(_clients(github)).reconcile(COMMENT, _ctx("a" * 32))

    assert not isinstance(result, Applied)


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (500, Ambiguous),
        (502, Ambiguous),
        (429, RetryableFailure),
        (403, PermanentFailure),
        (404, PermanentFailure),
        (422, PermanentFailure),
    ],
)
async def test_http_errors_map_to_send_results(
    github: FakeGitHub, status: int, kind: type[object]
) -> None:
    github.statuses.append(status)

    result = await GitHubLabelExecutor(_clients(github)).send(LABELS, _ctx())

    assert isinstance(result, kind)


async def test_a_timeout_on_a_write_is_ambiguous(github: FakeGitHub) -> None:
    github.lose_response.add("labels")

    assert isinstance(await GitHubLabelExecutor(_clients(github)).send(LABELS, _ctx()), Ambiguous)


async def test_a_failed_reconcile_read_is_undetermined(github: FakeGitHub) -> None:
    github.statuses.append(503)

    result = await GitHubCommentExecutor(_clients(github)).reconcile(COMMENT, _ctx())

    assert isinstance(result, Undetermined)


@pytest.mark.parametrize(
    ("executor", "params", "reason"),
    [
        (GitHubLabelExecutor, LABELS | {"labels": ["wontfix"]}, "unknown label"),
        (GitHubLabelExecutor, LABELS | {"number": 2}, "closed"),
        (GitHubCommentExecutor, COMMENT | {"number": 2}, "closed"),
        (GitHubCommentExecutor, COMMENT | {"number": 7}, "not found"),
        (GitHubCommentExecutor, COMMENT | {"instance": "ghe"}, "instance"),
    ],
)
async def test_preconditions_fail_with_a_reason(
    github: FakeGitHub, executor: type[GitHubLabelExecutor], params: dict[str, object], reason: str
) -> None:
    result = await executor(_clients(github)).check_preconditions(params, _ctx())

    assert isinstance(result, PreconditionResult)
    assert not result.ok
    assert reason in (result.reason or "")


async def test_invalid_params_are_a_permanent_failure(github: FakeGitHub) -> None:
    result = await GitHubCommentExecutor(_clients(github)).send({"repo": "o/r"}, _ctx())

    assert isinstance(result, PermanentFailure)
    assert github.requests == []


async def test_the_label_precondition_reads_every_label_page(github: FakeGitHub) -> None:
    github.repo("o/big", [f"l{n}" for n in range(250)], [FakeIssue(1, "Crash")])
    params = LABELS | {"repo": "o/big", "labels": ["l249"]}

    result = await GitHubLabelExecutor(_clients(github)).check_preconditions(params, _ctx())

    assert result == PreconditionResult(ok=True)


def _answering(response: httpx.Response) -> dict[str, httpx.AsyncClient]:
    transport = httpx.MockTransport(lambda _: response)
    return {"github.com": httpx.AsyncClient(transport=transport, base_url="https://api.github.com")}


@pytest.mark.parametrize(
    ("status", "headers", "message", "wait_s"),
    [
        (403, {"retry-after": "90"}, "slow down", 90),
        (429, {"retry-after": "90"}, "slow down", 90),
        (403, {}, "You have exceeded a secondary rate limit.", 60),
        (429, {}, "slow down", 60),
        (403, {"x-ratelimit-remaining": "0"}, "API rate limit exceeded", 600),
    ],
)
async def test_a_rate_limit_is_retried_after_the_wait_github_asks_for(
    status: int, headers: dict[str, str], message: str, wait_s: int
) -> None:
    if "x-ratelimit-remaining" in headers:
        headers = headers | {"x-ratelimit-reset": str(int(time.time()) + wait_s)}
    response = httpx.Response(status, headers=headers, json={"message": message})
    executor = GitHubLabelExecutor(_answering(response))

    for result in (
        await executor.send(LABELS, _ctx()),
        await executor.check_preconditions(LABELS, _ctx()),
    ):
        assert isinstance(result, RetryableFailure)
        assert result.retry_after_s == pytest.approx(wait_s, abs=5)  # pyright: ignore[reportUnknownMemberType]

    looked_up = await GitHubCommentExecutor(_answering(response)).reconcile(COMMENT, _ctx())
    assert isinstance(looked_up, Undetermined)
    assert looked_up.retry_after_s == pytest.approx(wait_s, abs=5)  # pyright: ignore[reportUnknownMemberType]


async def test_reconcile_reads_every_page_of_comments(github: FakeGitHub) -> None:
    executor = GitHubCommentExecutor(_clients(github))
    for n in range(100):
        await executor.send(COMMENT, _ctx(f"{n:032x}"))
    await executor.send(COMMENT, _ctx("f" * 32))

    assert isinstance(await executor.reconcile(COMMENT, _ctx("f" * 32)), Applied)


async def test_an_unreadable_precondition_is_retryable_and_skips_nothing(
    github: FakeGitHub,
) -> None:
    github.statuses.append(502)

    result = await GitHubLabelExecutor(_clients(github)).check_preconditions(LABELS, _ctx())

    assert isinstance(result, RetryableFailure)
    assert "502" in result.error


async def test_reconcile_skips_a_comment_without_a_user(github: FakeGitHub) -> None:
    comment = GitHubCommentExecutor(_clients(github))
    github.comments[("o/r", 1)] = [{"id": 9, "body": None, "html_url": "u", "user": None}]
    await comment.send(COMMENT, _ctx("a" * 32))

    assert isinstance(await comment.reconcile(COMMENT, _ctx("a" * 32)), Applied)


async def test_an_error_keeps_the_whole_answer_so_that_secrets_can_be_found_in_it() -> None:
    body = "x" * 190 + "write-token-that-a-proxy-echoes"  # crosses the 200th character

    result = await GitHubLabelExecutor(_answering(httpx.Response(400, text=body))).send(
        LABELS, _ctx()
    )

    assert isinstance(result, PermanentFailure)
    assert "write-token-that-a-proxy-echoes" in result.error
