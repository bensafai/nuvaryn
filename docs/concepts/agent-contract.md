# The Agent Contract

Your agent is a plain `pydantic_ai.Agent`. Nuvaryn does not subclass it, wrap it or ask you to
inherit from anything. What Nuvaryn needs to know about running the agent goes into a separate,
declarative object next to it: the **Agent Contract**.

```text
AgentContract
  name, version         identity; the version is part of the contract hash
  agent                 "module:attribute" of the pydantic-ai Agent
  plan_schema           "module:Class", a subclass of nuvaryn.Plan
  deps_factory          builds the agent's dependencies from read-only clients
  model_role            a role from [models.roles], never a model name
  triggers              webhook, schedule and manual bindings
  work_key              how events group into work items
  guard                 optional pure filter function
  limits                requests, tool calls, tokens, wall time, worst-case cost, attempts
  actions               the action types a plan may contain, each with an executor
  approval              "required" (the only value in Phase 1)
  reads                 integrations whose read clients the deps factory receives
```

This is how the fields connect your code to the parts of Nuvaryn that use it:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/what-you-write-dark.svg">
  <img src="../assets/diagrams/what-you-write-light.svg" alt="What you write, what Nuvaryn does: You bring an agent, a plan type and an executor. The contract connects them.">
</picture>

The full field list, with every rule, is in the contract reference that `nvrn agents:check` enforces.

## Plans, not tool calls

The agent's output type must be its `plan_schema`: a `Plan` with a short `conclusion` and a list of
actions. Each action is a pydantic model with a literal `type` and typed `params`. The plan is data.
Nothing happens when the model produces it.

The tools the agent may call during its run are for reading only: look up labels, search for
similar issues, fetch a file. Writing happens later, in an executor, after approval.

## Checks before anything runs

`nvrn agents:check` validates the contract of every `[agents.<name>]` entry, enabled or not, and
every worker start validates the enabled ones. Both report every problem
at once, each with a code:

| Code | What it catches |
|---|---|
| NVR-A001 | A dotted path does not resolve. |
| NVR-A002 | `agent` is not a plain `pydantic_ai.Agent`. |
| NVR-A003 | A forbidden capability, such as durable execution or `SpendLimits`. See [Known limits](../limits.md). |
| NVR-A004 | Deferred-tool approval: a tool with `requires_approval=True`, or deferred tool output. |
| NVR-A005 | The agent's output type is not the plan schema. |
| NVR-A006 | The plan's action types and the contract's `actions` differ, or an action model has no `params` field. |
| NVR-A007 | A `reconcilable` action whose executor has no `reconcile`. |
| NVR-A008 | The model role does not exist in settings. |
| NVR-A009 | The work key uses unknown fields or lacks a source-instance field. |
| NVR-A010 | Inconsistent limits, or a worst case above the daily cap. |
| NVR-A011 | A settings override loosens a contract limit. Settings may only tighten. |
| NVR-A012 | A bad cron expression or a duplicate schedule name. |
| NVR-A013 | `reads` names an integration without a configured read credential. |
| NVR-A014 | An executor without `check_preconditions` or `send`. |

## Limits

The contract's limits map onto pydantic-ai's own `UsageLimits` where they exist (requests, tool
calls, input and output tokens) and onto `agent.run(timeout=...)` for wall time. Nuvaryn adds two:
`max_output_tokens_per_request`, which the metering layer sends as the output ceiling of each
request, and `worst_case_usd`, the amount reserved from the daily budget before the run starts.

You can tighten limits per environment without touching code, for example in `nuvaryn.toml`:

```toml
[agents.triage.limits]
max_requests = 4
```

## The contract hash

Nuvaryn stores a hash of the canonical contract with every run. When you change the contract, new
runs carry the new hash, and old runs keep showing what they ran under.
