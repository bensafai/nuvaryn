"""Structured JSON logging with run and trace IDs and secret redaction."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, SecretStr

if TYPE_CHECKING:
    from nuvaryn.settings import Settings

REDACTED = "**********"

_run_id: ContextVar[int | None] = ContextVar("nuvaryn_run_id", default=None)
_trace_id: ContextVar[str | None] = ContextVar("nuvaryn_trace_id", default=None)


@contextmanager
def bind_run(*, run_id: int, trace_id: str) -> Generator[None]:
    """Every entry logged inside the block, in this task, carries the run and trace ID."""
    run_token, trace_token = _run_id.set(run_id), _trace_id.set(trace_id)
    try:
        yield
    finally:
        _trace_id.reset(trace_token)
        _run_id.reset(run_token)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "run_id": _run_id.get(),
            "trace_id": _trace_id.get(),
        }
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        elif record.exc_text:
            entry["exc"] = record.exc_text
        return json.dumps(entry, default=str)


class TextFormatter(logging.Formatter):
    """One readable line per entry, with the run and trace ID when inside a run."""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        if (run_id := _run_id.get()) is not None:
            line += f" run_id={run_id} trace_id={_trace_id.get()}"
        return line


def redactor(secrets: Iterable[SecretStr]) -> Callable[[str], str]:
    """A function that replaces every known secret value in a text."""
    values = sorted({v for s in secrets if (v := s.get_secret_value())}, key=len, reverse=True)

    def redact(text: str) -> str:
        for value in values:
            text = text.replace(value, REDACTED)
        return text

    return redact


class RedactionFilter(logging.Filter):
    """Replaces every known secret value in the message and the exception text."""

    def __init__(self, secrets: Iterable[SecretStr]) -> None:
        super().__init__()
        self._redact = redactor(secrets)

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg, record.args = self._redact(record.getMessage()), None
        if record.exc_info:
            record.exc_text = self._redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


def secret_values(model: BaseModel) -> list[SecretStr]:
    """All SecretStr values in a settings tree, for the redaction filter."""
    found: list[SecretStr] = []

    def walk(value: object) -> None:
        if isinstance(value, SecretStr):
            found.append(value)
        elif isinstance(value, BaseModel):
            for name in type(value).model_fields:
                walk(getattr(value, name))
        elif isinstance(value, dict):
            for item in value.values():  # pyright: ignore[reportUnknownVariableType]
                walk(item)  # pyright: ignore[reportUnknownArgumentType]
        elif isinstance(value, list):
            for item in value:  # pyright: ignore[reportUnknownVariableType]
                walk(item)  # pyright: ignore[reportUnknownArgumentType]

    walk(model)
    return found


def configure_logging(
    level: str, secrets: Iterable[SecretStr], fmt: Literal["json", "text"] = "json"
) -> None:
    """Root handler writing one entry per line to stderr, every known secret redacted."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    handler.addFilter(RedactionFilter(secrets))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)


def configure_from_settings(settings: Settings) -> None:
    """The first step of every runtime process: `logging.*` and all secrets in the settings."""
    configure_logging(settings.logging.level, secret_values(settings), settings.logging.format)
