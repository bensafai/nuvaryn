"""Structured JSON logs with run and trace IDs and secret redaction."""

from __future__ import annotations

import io
import json
import logging

from pydantic import SecretStr

from nuvaryn.runtime.logging import JsonFormatter, RedactionFilter, bind_run


def _logger(stream: io.StringIO, secrets: list[SecretStr]) -> logging.Logger:
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactionFilter(secrets))
    log = logging.getLogger("nuvaryn.test.logging")
    log.handlers = [handler]
    log.propagate = False
    log.setLevel(logging.INFO)
    return log


def test_entries_carry_run_and_trace_id_only_inside_a_run() -> None:
    stream = io.StringIO()
    log = _logger(stream, [])
    with bind_run(run_id=7, trace_id="t-1"):
        log.info("claimed %s", "run")
    log.info("idle")
    inside, outside = (json.loads(line) for line in stream.getvalue().splitlines())
    assert inside["msg"] == "claimed run"
    assert (inside["run_id"], inside["trace_id"], inside["level"]) == (7, "t-1", "INFO")
    assert outside["run_id"] is None
    assert outside["trace_id"] is None


def test_secret_values_are_redacted_in_message_args_and_exception() -> None:
    stream = io.StringIO()
    log = _logger(stream, [SecretStr("sk-live-123")])
    try:
        raise RuntimeError("auth failed for sk-live-123")
    except RuntimeError:
        log.exception("key %s rejected", "sk-live-123")
    out = stream.getvalue()
    assert "sk-live-123" not in out
    assert "**********" in json.loads(out)["msg"]


def test_secret_values_collects_every_secret_in_settings() -> None:
    from nuvaryn.runtime.logging import secret_values
    from nuvaryn.settings import load_settings

    env = {"NUVARYN_BUDGET__DAILY_CAP_USD": "1", "NUVARYN_PROVIDERS__OPENAI__API_KEY": "sk-a"}
    settings = load_settings("/nonexistent", env=env).settings
    assert [s.get_secret_value() for s in secret_values(settings)] == ["sk-a"]
