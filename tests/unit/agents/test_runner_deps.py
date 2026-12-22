"""The deps factory never sees a credential other than read tokens."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import BaseModel, SecretStr

from nuvaryn.agents.registry import AgentRegistration
from nuvaryn.agents.runner import AgentRunner
from nuvaryn.orchestration.ports import Claimed
from nuvaryn.routing.guard_capability import RunSentinel
from nuvaryn.settings.models import Settings


class _StopAfterDeps(BaseException):
    """Escapes the runner's failure handling: the test needs only what the factory was given."""


def _settings() -> Settings:
    return Settings.model_validate(
        {
            "budget": {"daily_cap_usd": "5"},
            "database": {"password": "db-password"},
            "providers": {"openai": {"api_key": "provider-key"}},
            "ingestion": {"sources": {"github": {"github.com": {"secrets": ["hmac"]}}}},
            "api": {"tokens": {"ben": {"scope": "approve", "values": ["approve-token"]}}},
            "integrations": {
                "github": {
                    "github.com": {"read_token": "read-token", "write_token": "write-token"},
                    "ghe": {"base_url": "https://ghe.example/api/v3", "write_token": "ghe-write"},
                }
            },
        }
    )


def _claimed() -> Claimed:
    run = SimpleNamespace(agent_name="triage", id=1, trace_id="t-1")
    return cast(
        "Claimed",
        SimpleNamespace(run=run, attempt_no=1, fencing_token=1, reservation_id=1, inputs=[]),
    )


def _registration(deps_factory: Any) -> AgentRegistration:
    limits = SimpleNamespace(max_output_tokens=None)
    contract = SimpleNamespace(
        limits=limits, model_role="default", embedding_role=None, reads=["github:github.com"]
    )
    return cast("AgentRegistration", SimpleNamespace(contract=contract, deps_factory=deps_factory))


async def _deps_settings(settings: Settings) -> Settings:
    seen: list[Settings] = []

    def factory(read_clients: object, given: Settings) -> object:
        seen.append(given)
        raise _StopAfterDeps

    runner = AgentRunner(
        {"triage": _registration(factory)},
        {},
        sink=cast(Any, None),
        guard=RunSentinel,
        read_clients={},
        settings=settings,
    )
    with pytest.raises(_StopAfterDeps):
        await runner.run(_claimed())
    return seen[0]


def _secret_paths(value: object, path: str = "") -> Iterator[str]:
    """Every SecretStr reachable from `value`, as a dotted path."""
    if isinstance(value, SecretStr):
        yield path
    elif isinstance(value, BaseModel):
        for name in type(value).model_fields:
            yield from _secret_paths(getattr(value, name), f"{path}.{name}")
    elif isinstance(value, dict):
        for key, item in cast("dict[str, object]", value).items():
            yield from _secret_paths(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(cast("list[object]", value)):
            yield from _secret_paths(item, f"{path}.{index}")


async def test_deps_factory_sees_no_credential_but_read_tokens() -> None:
    """Allowlist, not denylist: a secret field added later fails here until it is handled."""
    settings = _settings()
    assert len(list(_secret_paths(settings))) == 7  # the fixture really sets every kind

    given = await _deps_settings(settings)

    assert list(_secret_paths(given)) == [".integrations.github.github.com.read_token"]


async def test_deps_factory_never_sees_a_write_token() -> None:
    settings = _settings()
    instances = (await _deps_settings(settings)).integrations.github
    assert all(instance.write_token is None for instance in instances.values())
    read = instances["github.com"].read_token
    assert read is not None
    assert read.get_secret_value() == "read-token"
    # the original keeps its write tokens: a shallow copy mutated in place would fail here
    original = settings.integrations.github
    for name, value in (("github.com", "write-token"), ("ghe", "ghe-write")):
        token = original[name].write_token
        assert token is not None
        assert token.get_secret_value() == value


class _StopAtRun(BaseException):
    """Escapes the runner's own failure handling with the run kwargs."""


async def test_each_model_request_gets_the_configured_timeout() -> None:
    """`models.request_timeout_s` is the per-request `timeout` in `ModelSettings`."""
    seen: dict[str, Any] = {}

    async def run(prompt: str, **kwargs: Any) -> object:
        seen.update(kwargs)
        raise _StopAtRun

    def factory(read_clients: object, given: Settings) -> object:
        return object()

    registration = _registration(factory)
    cast(Any, registration).agent = SimpleNamespace(run=run)
    limits = cast(Any, registration).contract.limits
    for name in ("max_requests", "max_tool_calls", "max_input_tokens", "max_wall_time_s"):
        setattr(limits, name, None)
    limits.max_output_tokens_per_request = 64
    settings = _settings()
    settings.models.request_timeout_s = 7.5
    runner = AgentRunner(
        {"triage": registration},
        {"default": cast(Any, object())},
        sink=cast(Any, None),
        guard=RunSentinel,
        read_clients={},
        settings=settings,
    )
    with pytest.raises(_StopAtRun):
        await runner.run(_claimed())

    assert seen["model_settings"]["timeout"] == 7.5


@pytest.mark.parametrize(
    ("reads", "expected"),
    [
        (["github:github.com"], {"github:github.com": "public"}),
        (["github"], {"github:github.com": "public", "github:ghe": "internal"}),
        ([], {}),
    ],
)
async def test_deps_factory_receives_only_the_clients_its_contract_reads(
    reads: list[str], expected: dict[str, str]
) -> None:
    """The contract's `reads`: least privilege across integrations."""
    seen: list[object] = []

    def factory(read_clients: object, given: Settings) -> object:
        seen.append(read_clients)
        raise _StopAfterDeps

    registration = _registration(factory)
    cast(Any, registration).contract.reads = reads
    runner = AgentRunner(
        {"triage": registration},
        {},
        sink=cast(Any, None),
        guard=RunSentinel,
        read_clients={"github:github.com": "public", "github:ghe": "internal"},
        settings=_settings(),
    )
    with pytest.raises(_StopAfterDeps):
        await runner.run(_claimed())

    assert seen == [expected]


async def test_a_run_of_an_agent_that_is_not_enabled_fails_alone() -> None:
    runner = AgentRunner(
        {},
        {},
        sink=cast(Any, None),
        guard=RunSentinel,
        read_clients={},
        settings=_settings(),
    )

    outcome = await runner.run(_claimed())

    assert (outcome.result.state, outcome.result.failure_reason) == ("failed", "agent_not_enabled")


async def test_a_failing_deps_factory_fails_the_run_and_logs_the_cause(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def factory(read_clients: object, given: Settings) -> object:
        raise KeyError("github:ghe")

    runner = AgentRunner(
        {"triage": _registration(factory)},
        {},
        sink=cast(Any, None),
        guard=RunSentinel,
        read_clients={},
        settings=_settings(),
    )

    outcome = await runner.run(_claimed())

    assert (outcome.result.state, outcome.result.failure_reason) == ("failed", "unhandled_error")
    assert "github:ghe" in caplog.text
