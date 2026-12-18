"""Stop signals to a stop callback: SIGINT, SIGTERM and, on Windows, SIGBREAK.

The first signal calls `stop`, the second raises KeyboardInterrupt to force the exit. The previous
handlers are restored on exit. Off the main thread (an embedding host) nothing is installed.
Handlers run on the main thread between bytecodes, so an event loop callback must be thread-safe:
pass `lambda: loop.call_soon_threadsafe(event.set)`.
"""

from __future__ import annotations

import signal
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from types import FrameType
from typing import Any

SIGNALS = [
    sig
    for sig in (
        signal.SIGINT,
        signal.SIGTERM,
        getattr(signal, "SIGBREAK", None),  # Windows only
    )
    if sig is not None
]


@contextmanager
def on_stop_signals(stop: Callable[[], object]) -> Generator[None]:
    received: list[int] = []

    def handle(signum: int, frame: FrameType | None) -> None:
        if received:
            raise KeyboardInterrupt
        received.append(signum)
        stop()

    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous: dict[int, Any] = {sig: signal.signal(sig, handle) for sig in SIGNALS}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
