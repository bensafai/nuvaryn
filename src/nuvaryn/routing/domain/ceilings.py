"""Output-token ceiling per request."""

from __future__ import annotations

# Providers whose output ceiling also bounds the reasoning or thinking tokens they bill.
_CEILING_COVERS_REASONING = {"anthropic": True, "openai": True, "google": True}


class CeilingUnenforceable(Exception):
    """No output ceiling can be enforced for this request: refused before sending."""


class OutputBudgetExhausted(Exception):
    """The run has no output tokens left: the run stops as failed_limit."""


class CeilingBreached(Exception):
    """Reported output tokens exceed the ceiling: the run stops."""


def select_ceiling(
    *,
    provider: str,
    model: str,
    entry_ceiling: int | None,
    requested: int | None,
    remaining: int | None,
    reasoning: bool,
    ceiling_enforced: bool,
) -> int:
    if reasoning and not (_CEILING_COVERS_REASONING.get(provider, False) or ceiling_enforced):
        raise CeilingUnenforceable(
            f"{provider}:{model}: the provider does not attest that its ceiling bounds reasoning"
            " tokens (set ceiling_enforced = true or disable thinking)"
        )
    limits = [n for n in (requested, entry_ceiling, remaining) if n is not None]
    if not limits:
        raise CeilingUnenforceable(
            f"{provider}:{model}: no output-token ceiling, set max_output_tokens"
        )
    ceiling = min(limits)
    if ceiling < 1:
        raise OutputBudgetExhausted("the run's output-token budget is used up")
    return ceiling
