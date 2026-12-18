"""Role resolution from settings.

Model identifiers come only from settings, so changing a role's model is a settings change.
A role's chain becomes a pydantic-ai `FallbackModel` over one metered model per entry
(pydantic-ai 2.81.0 `models/fallback.py`: tries each model in order, moves on at `ModelAPIError`).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel

from nuvaryn.settings.models import ModelEntry, ModelsSettings


@dataclass(frozen=True, slots=True)
class ResolvedRole:
    role: str
    chain_index: int
    entry: ModelEntry


def resolve_chain(
    models: ModelsSettings, role: str, *, embedding: bool = False
) -> list[ResolvedRole]:
    roles = models.embedding_roles if embedding else models.roles
    chain = roles.get(role)
    if chain is None:
        raise LookupError(f"model role {role!r} is not configured (roles: {sorted(roles)})")
    return [ResolvedRole(role, i, entry) for i, entry in enumerate(chain.chain)]


def resolve_role(models: ModelsSettings, role: str, *, embedding: bool = False) -> ResolvedRole:
    """The first chain entry: the model a role uses while its providers answer."""
    return resolve_chain(models, role, embedding=embedding)[0]


def chain_model(routes: Sequence[ResolvedRole], wrap: Callable[[ResolvedRole], Model]) -> Model:
    """One wrapped (metered) model per entry, behind a `FallbackModel` when there are several."""
    first, *rest = [wrap(route) for route in routes]
    return FallbackModel(first, *rest) if rest else first
