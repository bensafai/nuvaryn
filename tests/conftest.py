import logging
from collections.abc import Iterator

import pytest

from nuvaryn.runtime.logging import JsonFormatter, TextFormatter


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _no_leaked_log_handler() -> Iterator[None]:  # pyright: ignore[reportUnusedFunction]
    """Commands install a root handler on the stderr pytest captured. Left behind, it prints a
    traceback for every later log line, because that stream is closed."""
    root = logging.getLogger()
    level = root.level
    yield
    root.setLevel(level)
    for handler in list(root.handlers):
        if isinstance(handler.formatter, JsonFormatter | TextFormatter):
            root.removeHandler(handler)


pytest_plugins = ["pytester", "netguard"]
