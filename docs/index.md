# Nuvaryn documentation

Nuvaryn runs pydantic-ai agents that wake up on their own: a webhook arrives, a schedule fires, or
someone dispatches work by hand. The agent reads what it needs, proposes a plan, and stops. A person
approves the plan, and only then does an executor touch the outside world. Every step lands in one
database, the ledger, so a crash never loses work and never repeats a side effect it should not.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/big-idea-dark.svg">
  <img src="assets/diagrams/big-idea-light.svg" alt="The AI proposes. A person decides: The AI prepares the work on its own. Nothing outside changes until someone says yes.">
</picture>

Start with the [Quickstart](quickstart.md). It takes about ten minutes and needs no API key.
Prefer pictures? See [Nuvaryn in diagrams](diagrams.md).
Learning how production agent systems work? Follow the [learning path](learn.md).

## Concepts

Read these in order the first time. Each page is short.

1. [Triggers](concepts/triggers.md): how work enters the system.
2. [Work items](concepts/work-items.md): how many events about one thing become one run.
3. [The ledger](concepts/ledger.md): the single source of truth, leases and fencing tokens.
4. [The Agent Contract](concepts/agent-contract.md): what an agent declares about itself.
5. [Approvals](concepts/approvals.md): the human gate between a plan and its effects.
6. [Effect classes](concepts/effect-classes.md): how executors avoid doing things twice.
7. [Budgets](concepts/budgets.md): hard daily spending caps, enforced before each request.
8. [Model roles](concepts/roles.md): model choice in settings, not in code.

## Guides

- [GitHub issue triage](guides/github-triage.md): the reference application, end to end.
- [Databases](databases.md): SQLite or PostgreSQL, and what changes between them.
- [Deployment](deployment.md): processes, configuration and a single-VPS setup.
- [Testing](testing.md): the pytest plugin and what the framework suite proves.

## Background

- [Learning path](learn.md): each production pattern mapped to its code and its test.
- [Design and architecture](design.md): user stories, state machines, package layout.
- [How Nuvaryn compares](comparison.md) to pydantic-ai alone, LangGraph, Temporal and others.
- [FAQ](faq.md) and [roadmap](roadmap.md).

## Reference

- [Settings](reference/settings.md), generated from the settings schema.
- [CLI](reference/cli.md), generated from the `nvrn` command.

## Limits and security

- [Threat model](threat-model.md): what Nuvaryn protects against, and what it does not.
- [Known limits](limits.md): unsupported upstream features, the metered path, cost accuracy and
  the residual pre-send window.
