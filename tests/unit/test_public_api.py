"""The public API."""

import nuvaryn
from nuvaryn import hooks
from nuvaryn.agents.contract import ActionType, AgentContract, Plan


def test_public_api_exports_the_contract_types() -> None:
    assert sorted(nuvaryn.__all__) == ["ActionType", "AgentContract", "Plan", "hooks"]
    assert (nuvaryn.AgentContract, nuvaryn.Plan, nuvaryn.ActionType, nuvaryn.hooks) == (
        AgentContract,
        Plan,
        ActionType,
        hooks,
    )
