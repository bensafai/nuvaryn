"""Optional, vendor-neutral telemetry export."""

from __future__ import annotations

from collections.abc import AsyncIterator, Generator, Mapping
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from integration.conftest import project  # noqa: F401  # pyright: ignore[reportUnusedImport]
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.agents.registry import load_registry
from nuvaryn.cli import preflight
from nuvaryn.cli.main import app
from nuvaryn.ingestion.dispatcher import work_item_rules
from nuvaryn.routing.telemetry import NoopExporter, OtelExporter, exporter_from_settings
from nuvaryn.runtime.roles import ledger_engine
from nuvaryn.settings import load_settings
from nuvaryn.settings.models import Settings
from nuvaryn.testing.clock import ControllableClock
from nuvaryn.testing.runtime import Runtime, make_fake_model

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
CANARY = "sk-canary-0123456789"
PLAN: dict[str, Any] = {"conclusion": "c", "actions": [{"type": "note", "params": {"text": "x"}}]}


def test_export_is_off_by_default() -> None:
    settings = Settings.model_validate({"budget": {"daily_cap_usd": "5"}})
    assert settings.telemetry.enabled is False
    assert isinstance(exporter_from_settings(settings), NoopExporter)


def test_enabled_telemetry_without_the_extra_exits_4(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    toml = '[budget]\ndaily_cap_usd = "5"\n[telemetry]\nenabled = true\n'
    (tmp_path / "nuvaryn.toml").write_text(toml, encoding="utf-8")

    def available(name: str) -> bool:
        return not name.startswith("opentelemetry")

    monkeypatch.setattr(preflight, "module_available", available)
    result = CliRunner().invoke(app, ["--settings", str(tmp_path / "nuvaryn.toml")])
    assert result.exit_code == 4
    assert 'uv add "nuvaryn[telemetry]"' in result.output


def _recording() -> tuple[OtelExporter, Any]:
    """An exporter over an in-memory SDK pipeline. Needs the `telemetry` extra (CI installs it)."""
    sdk_trace = pytest.importorskip("opentelemetry.sdk.trace")
    export = pytest.importorskip("opentelemetry.sdk.trace.export")
    in_memory = pytest.importorskip("opentelemetry.sdk.trace.export.in_memory_span_exporter")
    memory = in_memory.InMemorySpanExporter()
    provider = sdk_trace.TracerProvider()
    provider.add_span_processor(export.SimpleSpanProcessor(memory))
    return OtelExporter(provider), memory


def test_spans_carry_the_run_id_and_continue_the_run_trace() -> None:
    exporter, memory = _recording()
    with exporter.span("nuvaryn.run", {"nuvaryn.run_id": 7, "nuvaryn.trace_id": TRACE_ID}):
        pass
    [span] = memory.get_finished_spans()
    assert span.name == "nuvaryn.run"
    assert span.attributes["nuvaryn.run_id"] == 7
    assert span.attributes["nuvaryn.trace_id"] == TRACE_ID
    assert span.context.trace_id == int(TRACE_ID, 16)  # the ledger trace ID is the OTel trace ID


def test_secret_looking_attributes_are_never_exported() -> None:
    exporter, memory = _recording()
    attributes = {"nuvaryn.run_id": 1, "api_key": CANARY, "auth_token": CANARY, "password": CANARY}
    with exporter.span("nuvaryn.run", attributes):
        pass
    [span] = memory.get_finished_spans()
    assert CANARY not in repr(dict(span.attributes))
    assert dict(span.attributes) == {"nuvaryn.run_id": 1}


class _Recorder:
    def __init__(self) -> None:
        self.spans: list[tuple[str, dict[str, str | int | float]]] = []

    def span(
        self, name: str, attributes: Mapping[str, str | int | float]
    ) -> AbstractContextManager[None]:
        @contextmanager
        def record() -> Generator[None]:
            self.spans.append((name, dict(attributes)))
            yield

        return record()


@pytest.fixture
async def runtime(project: Path) -> AsyncIterator[Runtime]:  # noqa: F811
    settings = load_settings(project, profile="test").settings
    engine = ledger_engine(settings, project)
    clock = ControllableClock()
    ledger = SqlLedger(engine, clock, work_item_rules=work_item_rules(settings))
    models = {"default": make_fake_model(settings, custom_output_args=PLAN)}
    try:
        yield Runtime(ledger, clock, settings, load_registry(settings), models)
    finally:
        await engine.dispose()


async def test_each_run_attempt_is_one_span_with_run_and_trace_id(runtime: Runtime) -> None:
    recorder = _Recorder()
    runtime.telemetry = recorder
    await runtime.dispatch("triage", {"key": "a"})
    await runtime.drain()
    async with runtime.ledger.reader() as reader:
        [run] = await reader.list_runs()
    [(name, attributes)] = recorder.spans
    assert name == "nuvaryn.run"
    assert attributes == {
        "nuvaryn.run_id": run.id,
        "nuvaryn.trace_id": run.trace_id,
        "nuvaryn.agent": "triage",
        "nuvaryn.attempt": 1,
    }
