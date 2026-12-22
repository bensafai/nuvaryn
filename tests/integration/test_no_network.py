"""The suite fails on any connection to a model-provider host.

The guard lives in `tests/netguard.py` and is loaded for the whole suite by `tests/conftest.py`.
It records every attempt and fails the session at the end, so a test that swallows the exception
cannot hide a provider call.
"""

import socket
from pathlib import Path

import pytest

import netguard

pytestmark = pytest.mark.no_network

GUARD_SOURCE = Path(netguard.__file__).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "host",
    ["api.openai.com", "api.anthropic.com", "generativelanguage.googleapis.com", "API.OpenAI.com."],
)
def test_resolving_a_provider_host_is_refused(host: str) -> None:
    with pytest.raises(netguard.ProviderCallError):
        socket.getaddrinfo(host, 443)
    assert netguard.take_violations() == [f"{host}:443"]


def test_the_local_ollama_port_counts_as_a_provider() -> None:
    with socket.socket() as sock, pytest.raises(netguard.ProviderCallError):
        sock.connect(("127.0.0.1", 11434))
    assert netguard.take_violations() == ["127.0.0.1:11434"]


def test_other_hosts_are_not_refused() -> None:
    assert netguard.is_provider("api.github.com", 443) is False
    assert netguard.is_provider("localhost", 55432) is False
    assert netguard.is_provider("notopenai.com", 443) is False


def test_a_swallowed_provider_call_still_fails_the_session(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(GUARD_SOURCE)
    pytester.makepyfile(
        """
        import socket

        def test_hides_the_call():
            try:
                socket.getaddrinfo("api.openai.com", 443)
            except Exception:
                pass
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:randomly")
    result.assert_outcomes(passed=1)
    assert result.ret != 0
    result.stdout.fnmatch_lines(["*model-provider*api.openai.com:443*"])


def test_a_clean_session_passes(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(GUARD_SOURCE)
    pytester.makepyfile("def test_ok():\n    assert True\n")
    result = pytester.runpytest_subprocess("-p", "no:randomly")
    assert result.ret == 0
