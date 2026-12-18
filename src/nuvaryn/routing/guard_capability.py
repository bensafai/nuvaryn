"""Run sentinel: binds the run to every metered model and refuses anything else.

`get_wrapper_model` is called for every attempt at a model request, including models a capability
such as `ModelFallback` swaps in, so no request of the run can bypass metering.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel

from nuvaryn.routing.metering import MeteredModel, RunMeter, UnmeteredModelError


@dataclass
class RunSentinel(AbstractCapability[Any]):
    meter: RunMeter

    def get_wrapper_model(self, model: Model) -> Model | None:
        if isinstance(model, MeteredModel):
            return model.bound(self.meter)
        # A FallbackModel arrives whole: bind each entry, so each attempt books its own record.
        # shortcut: rebuilt with the default fallback_on, the only one chain_model creates.
        if isinstance(model, FallbackModel) and all(
            isinstance(m, MeteredModel) for m in model.models
        ):
            first, *rest = [
                m.bound(self.meter) for m in model.models if isinstance(m, MeteredModel)
            ]
            return FallbackModel(first, *rest)
        raise UnmeteredModelError(f"model {model.model_id} is not metered")
