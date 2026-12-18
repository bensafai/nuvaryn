"""Every request the fake model receives carries an output-token ceiling, also the last
request of a run whose remaining output budget is below the per-request ceiling."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.usage import RequestUsage

from nuvaryn.adapters.ledger.repo import SqlLedger

from .test_run_limits import (
    _contract,  # pyright: ignore[reportPrivateUsage]
    _loop,  # pyright: ignore[reportPrivateUsage]
    _queue,  # pyright: ignore[reportPrivateUsage]
    ledger,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)

pytestmark = pytest.mark.output_ceilings


@pytest.mark.parametrize(
    "limits",
    [
        {"max_output_tokens": 10_000, "max_output_tokens_per_request": 1_000},
        {"max_output_tokens": 250, "max_output_tokens_per_request": 100},
        {"max_output_tokens": 35, "max_output_tokens_per_request": 10},
    ],
)
async def test_every_request_carries_an_output_token_ceiling(
    ledger: SqlLedger,  # noqa: F811
    limits: dict[str, int],
) -> None:
    ceilings: list[Any] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        ceiling = (info.model_settings or {}).get("max_tokens")
        ceilings.append(ceiling)
        parts = (
            [ToolCallPart("final_result", {"conclusion": "done", "actions": []})]
            if len(ceilings) >= 6
            else [ToolCallPart("look", {})]
        )
        return ModelResponse(
            parts=parts, usage=RequestUsage(input_tokens=10, output_tokens=ceiling or 1)
        )

    contract = _contract(**limits)
    await _queue(ledger, contract)
    await _loop(ledger, contract, answer).run_once()

    assert ceilings  # the run reached the model
    per_request = limits["max_output_tokens_per_request"]
    remaining = limits["max_output_tokens"]
    for ceiling in ceilings:
        assert isinstance(ceiling, int)
        assert 0 < ceiling <= min(per_request, remaining)
        remaining -= ceiling
