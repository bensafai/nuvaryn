"""Socket guard: no network call to a model provider during the test suite.

Loaded as a pytest plugin by `tests/conftest.py`. It refuses name resolution of provider hosts and
connections to the local Ollama port, records every attempt and fails the session at the end, so
a test that swallows the error still turns CI red. Subprocesses are not covered: tests that spawn
Python processes install their own guard (see test_time_to_triage.py).
"""

import socket
from typing import Any

import pytest

PROVIDER_DOMAINS = (
    "openai.com",
    "anthropic.com",
    "googleapis.com",
    "mistral.ai",
    "groq.com",
    "cohere.ai",
    "cohere.com",
    "deepseek.com",
    "x.ai",
    "openrouter.ai",
    "together.xyz",
    "fireworks.ai",
    "huggingface.co",
)
OLLAMA_PORT = 11434

_violations: list[str] = []
_original_getaddrinfo = socket.getaddrinfo
_original_connect = socket.socket.connect
_original_connect_ex = socket.socket.connect_ex


class ProviderCallError(OSError):
    """Raised instead of reaching a model provider. An OSError, so callers see a network failure."""


def is_provider(host: object, port: object) -> bool:
    if port == OLLAMA_PORT:
        return True
    if not isinstance(host, str):
        return False
    name = host.lower().rstrip(".")
    return any(name == d or name.endswith("." + d) for d in PROVIDER_DOMAINS)


def take_violations() -> list[str]:
    """Return and clear the recorded attempts (tests that probe the guard on purpose use this)."""
    found = list(_violations)
    _violations.clear()
    return found


def _refuse(host: object, port: object) -> None:
    if is_provider(host, port):
        _violations.append(f"{host}:{port}")
        raise ProviderCallError(f"model-provider connection refused in tests: {host}:{port}")


def _getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
    _refuse(host, port)
    return _original_getaddrinfo(host, port, *args, **kwargs)


def _refuse_address(address: Any) -> None:
    if isinstance(address, tuple):
        _refuse(address[0], address[1])  # pyright: ignore[reportUnknownArgumentType]


def _connect(self: socket.socket, address: Any) -> None:
    _refuse_address(address)
    _original_connect(self, address)


def _connect_ex(self: socket.socket, address: Any) -> int:
    _refuse_address(address)
    return _original_connect_ex(self, address)


def pytest_configure(config: pytest.Config) -> None:
    socket.getaddrinfo = _getaddrinfo
    socket.socket.connect = _connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _connect_ex  # type: ignore[method-assign]


def pytest_unconfigure(config: pytest.Config) -> None:
    socket.getaddrinfo = _original_getaddrinfo
    socket.socket.connect = _original_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _original_connect_ex  # type: ignore[method-assign]


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if not _violations:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_line(f"model-provider calls: {', '.join(_violations)}")
    session.exitstatus = pytest.ExitCode.TESTS_FAILED
