"""A real importable module with sample agents, so dotted-path resolution runs for real."""

from __future__ import annotations

import sys
from collections.abc import Generator
from pathlib import Path

import pytest

SAMPLE_MODULE = "nvrn_check_sample"

SAMPLE_SOURCE = """
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, DeferredToolRequests
from pydantic_ai.agent import WrapperAgent
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models.test import TestModel
from pydantic_ai.toolsets import ApprovalRequiredToolset, ExternalToolset, FunctionToolset

from nuvaryn.agents.contract import Plan
from nuvaryn.governance.ports import ExecutorAdapter


class AddLabel(BaseModel):
    label: str


class Comment(BaseModel):
    body: str


class AddLabelAction(BaseModel):
    type: Literal["add_label"]
    params: AddLabel


class CommentAction(BaseModel):
    type: Literal["comment"]
    params: Comment


class TriagePlan(Plan):
    actions: list[Annotated[AddLabelAction | CommentAction, Field(discriminator="type")]]


class FlatAction(BaseModel):
    type: Literal["add_label"]
    label: str


class FlatPlan(Plan):
    actions: list[FlatAction]


class LabelOnlyPlan(Plan):
    actions: list[AddLabelAction]


class NotAPlan(BaseModel):
    conclusion: str


@dataclass
class TemporalDurability(AbstractCapability[object]):
    pass


@dataclass
class SpendLimits(AbstractCapability[object]):
    pass


@dataclass
class StepPersistence(AbstractCapability[object]):
    pass


@dataclass
class WrapUpAtLimits(AbstractCapability[object]):
    pass


# similar names that are not the harness classes: agent behavior only, allowed
@dataclass
class StepLogging(AbstractCapability[object]):
    pass


@dataclass
class WrapUpPrompt(AbstractCapability[object]):
    pass


agent = Agent(TestModel(), output_type=TriagePlan)
label_only = Agent(TestModel(), output_type=LabelOnlyPlan)
flat = Agent(TestModel(), output_type=FlatPlan)
not_a_plan = Agent(TestModel(), output_type=NotAPlan)
wrapped = WrapperAgent(agent)
not_an_agent = object()
durable = Agent(TestModel(), output_type=TriagePlan, capabilities=[TemporalDurability()])
spend = Agent(TestModel(), output_type=TriagePlan, capabilities=[SpendLimits()])
steps = Agent(TestModel(), output_type=TriagePlan, capabilities=[StepPersistence()])
wrap_up = Agent(TestModel(), output_type=TriagePlan, capabilities=[WrapUpAtLimits()])
step_logging = Agent(TestModel(), output_type=TriagePlan, capabilities=[StepLogging()])
wrap_up_prompt = Agent(TestModel(), output_type=TriagePlan, capabilities=[WrapUpPrompt()])
deferred_output = Agent(TestModel(), output_type=[TriagePlan, DeferredToolRequests])
external = Agent(TestModel(), output_type=TriagePlan, toolsets=[ExternalToolset([])])

approval_tool = Agent(TestModel(), output_type=TriagePlan)


@approval_tool.tool_plain(requires_approval=True)
def delete_repo() -> str:
    return "no"


_search = FunctionToolset()


@_search.tool_plain
def search() -> str:
    return "results"


approval_toolset = Agent(
    TestModel(), output_type=TriagePlan, toolsets=[ApprovalRequiredToolset(_search)]
)


class LabelExecutor:
    action_type = "add_label"

    async def check_preconditions(self, params, ctx): ...

    async def send(self, params, ctx): ...


class InheritingExecutor(ExecutorAdapter):
    async def send(self, params, ctx): ...


class ReconcilingExecutor(LabelExecutor):
    async def reconcile(self, params, ctx): ...


def make_deps(read_clients, settings):
    return None


async def async_guard(event):
    return False


def guard(event):
    return True
"""


@pytest.fixture(scope="session", autouse=True)
def sample_module(tmp_path_factory: pytest.TempPathFactory) -> Generator[str]:
    directory: Path = tmp_path_factory.mktemp("sample")
    (directory / f"{SAMPLE_MODULE}.py").write_text(SAMPLE_SOURCE, encoding="utf-8")
    sys.path.insert(0, str(directory))
    try:
        yield SAMPLE_MODULE
    finally:
        sys.path.remove(str(directory))
        sys.modules.pop(SAMPLE_MODULE, None)
