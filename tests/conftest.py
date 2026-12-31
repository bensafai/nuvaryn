import logging
from collections.abc import Iterator

import pytest
from pydantic_ai.models.test import TestModel

from nuvaryn.runtime.logging import JsonFormatter, TextFormatter


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session", autouse=True)
def _prices_loaded() -> None:  # pyright: ignore[reportUnusedFunction]
    """The first model of a process loads the bundled price list. Under coverage before Python
    3.14 that blocks for 10 s and more, too long for a test that waits with a time limit."""
    TestModel()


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
