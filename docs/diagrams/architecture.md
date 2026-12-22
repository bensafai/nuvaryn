# Architecture in six diagrams

From the outside in: your code, the systems around it, the processes, the package, the tables and
the servers. Back to [all diagrams](../diagrams.md).

## What you write, what Nuvaryn does

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/what-you-write-dark.svg">
  <img src="../assets/diagrams/what-you-write-light.svg" alt="What you write, what Nuvaryn does: You bring an agent, a plan type and an executor. The contract connects them.">
</picture>

Read one row at a time. On the left is what you write, in the middle the field of the
`AgentContract` that announces it, on the right the part of Nuvaryn that uses it. The agent stays a
plain pydantic-ai `Agent`. The amber row is the one without code: the approval gate is always there
and cannot be switched off.

More: [the Agent Contract](../concepts/agent-contract.md).

## System context

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/system-context-dark.svg">
  <img src="../assets/diagrams/system-context-light.svg" alt="System context: Who and what a Nuvaryn application talks to (C4 level 1).">
</picture>

Everything you build with Nuvaryn is one application in the middle. Three kinds of people work with
it, often the same person in a small team. GitHub is connected in both directions: events come in
with a signature, and writes go out only after approval. Dashed boxes are optional or yours to
build.

More: [the GitHub triage guide](../guides/github-triage.md).

## Processes and the ledger

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/containers-dark.svg">
  <img src="../assets/diagrams/containers-light.svg" alt="Processes and the ledger: The processes never call each other. They only read and write rows (C4 level 2).">
</picture>

Three long-running processes and the CLI share one database and never call each other. `nvrn serve`
stores an event and is done. A worker finds it later. That is why you can restart any process at any
time: whatever it was doing is still in the ledger.

Inside the worker, run slots and executor slots are separate. Run slots call the model with a read
token. Executor slots hold the write token and never call a model.

More: [the ledger](../concepts/ledger.md), [deployment](../deployment.md).

## Inside the package

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/modules-dark.svg">
  <img src="../assets/diagrams/modules-light.svg" alt="Inside the package: Package view: five contexts with pure rules, connected only through ports.">
</picture>

Each of the five contexts has the same three layers: services on top, a `ports.py` with the
interfaces it offers or needs, and a `domain/` package with pure rules. Adapters at the bottom
implement the ports, so the rules know nothing about SQL or HTTP and can be tested without either.

The matrix shows which contexts use each other. An architecture test fails when a context imports
anything of another one except its ports.

More: [design and architecture](../design.md#solution-architecture).

## The ledger schema

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/ledger-schema-dark.svg">
  <img src="../assets/diagrams/ledger-schema-light.svg" alt="The ledger schema: All 17 tables with their key columns and relations.">
</picture>

Follow the colours to find your way. Blue tables record what came in, violet ones the run and its
cost, amber ones the plan and the decision, green ones what was done. A good first path is
`trigger_events` → `work_items` → `runs` → `plans` → `approvals` → `executions`.

The four constraints at the bottom left matter most. Rules such as "an event is stored once" hold
because the database refuses the second row, even if two processes try at the same moment.

More: [the ledger](../concepts/ledger.md), [databases](../databases.md).

## Two ways to run it

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/deployment-dark.svg">
  <img src="../assets/diagrams/deployment-light.svg" alt="Two ways to run it: Start with one server and a file. Move to PostgreSQL when one worker is not enough.">
</picture>

Start on the left. One server, one file and one worker process with several slots go a long way.
Move to the right when you need more workers or more than one host. Your agents and contracts do not
change, only the database URL and the number of processes.

More: [deployment](../deployment.md), [databases](../databases.md).

## Next

[Lifecycle](lifecycle.md): what happens inside these processes, step by step.
