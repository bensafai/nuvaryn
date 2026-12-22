# Quickstart

In about ten minutes you will create a project, run its offline test, and walk one plan through
approval by hand. You need [uv](https://docs.astral.sh/uv/) and nothing else: no API key, no
database server, no network access to a model provider.

## 1. Create a project

Until the first release, the `nuvaryn` package on PyPI only reserves the name, so run `nvrn`
from a checkout. Run these lines from the folder that should hold the clone, not from inside it
(if you already cloned and are inside `nuvaryn/`, run `cd ..` first):

```bash
git clone https://github.com/bensafai/nuvaryn.git
uvx --from ./nuvaryn nvrn init hello --no-input
cd hello
```

After the first release, `uvx --from nuvaryn nvrn init hello --no-input` does the same without
the clone.

`init` writes a small project:

```text
hello/
  nuvaryn.toml          settings, with dev, test and prod profiles
  .env.example          the secrets you will need later
  app/agents/hello.py   the hello-world agent
  tests/test_hello.py   an offline end-to-end test
  migrations/           your own database migrations, empty for now
  .github/workflows/    a CI template that never calls a real model
```

## 2. Run the offline test

```bash
uv run pytest
```

The test dispatches the agent, lets a fake model propose a plan, checks that nothing happened yet,
approves the plan, and checks that the executor ran exactly once. It passes without a network
connection. That loop is the whole idea of Nuvaryn in miniature.

## 3. Read the agent

Here is the generated agent in full. It is a plain pydantic-ai `Agent` plus a contract that tells
Nuvaryn how to run it.

```python
# app/agents/hello.py
"""Hello world: plans one note per dispatch. The note is written only after approval."""
from typing import Literal

from pydantic import BaseModel
from pydantic_ai import Agent
from nuvaryn import AgentContract, Plan
from nuvaryn.governance.ports import PreconditionResult, Success

class Note(BaseModel):
    text: str

class NoteAction(BaseModel):
    type: Literal["note"]
    params: Note

class HelloPlan(Plan):
    actions: list[NoteAction]

agent = Agent(output_type=HelloPlan, instructions="Propose one friendly note.")

class NoteExecutor:  # the only place with side effects, run after approval
    async def check_preconditions(self, params: object, ctx: object) -> PreconditionResult:
        return PreconditionResult(ok=True)

    async def send(self, params: dict[str, object], ctx: object) -> Success:
        print(Note.model_validate(params).text)  # params arrive as plain JSON
        return Success(external_ref=None)

P = "app.agents.hello"
contract = AgentContract.model_validate({
    "schema_version": 1, "name": "hello", "version": "1", "agent": f"{P}:agent",
    "plan_schema": f"{P}:HelloPlan", "deps_factory": f"{P}:make_deps", "model_role": "default",
    "triggers": [{"kind": "manual"}], "work_key": "hello:{source_instance}", "reads": [],
    "limits": {"max_requests": 3, "max_tool_calls": 1, "max_input_tokens": 8000,
               "max_output_tokens": 1000, "max_output_tokens_per_request": 500,
               "max_wall_time_s": 60, "worst_case_usd": "0.10"}, "approval": "required",
    "actions": [{"type": "note", "params_schema": f"{P}:Note", "effect_class": "idempotent",
                 "executor": f"{P}:NoteExecutor"}]})
def make_deps(read_clients: object, settings: object) -> None:  # no read clients needed
    return None
```

Three things are worth noticing:

- The agent's output is a `Plan`, a list of typed actions. The model never calls a tool that writes.
- `NoteExecutor` is the only code with a side effect, and Nuvaryn calls it only after a person
  approved the exact plan.
- The contract carries hard limits: three model requests, 1,000 output tokens, at most ten cents
  of worst-case spend per run.

## 4. Check the contract

The default dev profile wants a real API key. Until you have one, use the test profile, which
forces offline mode, and check the contract:

```bash
export NUVARYN_PROFILE=test
uv run nvrn agents:check
```

It prints `hello: ok`. A broken contract lists every problem at once, each with an `NVR-A0xx` code.

## 5. Walk a plan through by hand

Still in the test profile, create the ledger:

```bash
uv run nvrn migrate
```

Start the runtime in one terminal. It runs the dispatcher, a worker and the executor in one process:

```text
uv run nvrn dev
```

The API listens on `127.0.0.1:8000`. When another program already uses that port, `nvrn dev` takes
the next free one and logs the address it listens on. `nvrn serve` never moves and exits instead.

In a second terminal (also with `NUVARYN_PROFILE=test`), dispatch work and look at the plan:

```text
uv run nvrn dispatch hello
uv run nvrn approvals list
uv run nvrn approvals show <approval-id>
```

`show` prints the plan and its hash. Approve it with that hash, so you approve exactly what you saw:

```text
uv run nvrn approvals approve <approval-id> --plan-hash <hash>
uv run nvrn runs show <run-id>
```

Under the test profile the model is an offline stand-in that fills the plan with placeholder
values, so the first terminal prints `a` and `runs show` lists the execution as `succeeded`. If
someone changed the plan between your `show` and your `approve`, the hash would not match and the
approval would be refused.

## 6. Use a real model

Copy `.env.example` to `.env`, put your API key in it, and set a model in `nuvaryn.toml`:

```toml
[models.roles.default]
chain = [{ provider = "openai", model = "gpt-5-mini" }]
```

Then unset `NUVARYN_PROFILE` (the dev profile is the default) and repeat step 5. The model name is
an example. Nuvaryn never hard-codes one: it always comes from settings.

## 7. Your own agent

```bash
uv run nvrn make:agent triage
uv run pytest tests/agents/test_triage.py
```

The test fails until you fill in the stubs. `make:agent` creates the package `app/agents/triage/` and prints how to enable it. In
`nuvaryn.toml`, add `"triage"` to the `enabled` list of the existing `[agents]` table and append
the agent's own table. Do not add a second `[agents]` header: TOML refuses a table declared twice.

```toml
[agents]
enabled = ["hello", "triage"]  # the existing line, with "triage" added

[agents.triage]  # appended
contract = "app.agents.triage.contract:contract"
```

Then fill the stubs: the triggers and actions in `contract.py`, the plan model in `schemas.py`,
the instructions in `prompts.py`, and the read-only tools in `agent.py`. In
`tests/agents/test_triage.py`, replace each `pytest.fail` line with an assertion on the plan.
Check the contract and run the tests again. Both pass offline:

```bash
uv run nvrn agents:check
uv run pytest tests/agents/test_triage.py
```

A name that matches an existing module such as `app/agents/hello.py` is refused, because the new
package would hide it.

## Next

- `nvrn init demo --example github-triage` creates the reference application, explained in the
  [GitHub triage guide](guides/github-triage.md).
- The [concepts](index.md#concepts) explain what happened behind each command.
