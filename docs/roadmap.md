# Roadmap

Nuvaryn grows in phases. Each phase builds only on the ledger tables and ports that exist or that it
adds, so earlier guarantees keep holding. Dates are not promised. Ideas and votes are welcome in
[Discussions](https://github.com/bensafai/nuvaryn/discussions).

## Now: the runtime foundation

Done and tested: triggers, work items, the ledger on SQLite and PostgreSQL, budgets, model roles,
approvals, safe execution, the control API, the CLI and the GitHub triage reference application.

Still open before the first release:

- the first PyPI release,
- a green CI matrix on Linux, macOS and Windows,
- a usability study with five developers new to the project.

## Next: execution and memory

- Sandboxed code execution.
- An optional external durable-execution engine around the agent call, so a lost attempt no longer
  re-runs the whole agent step.
- Knowledge and retrieval: ingestion, chunking, embedding routing, retrieval and vector metadata.

## Later

- **Coding agents** inside the sandbox, with pull request creation as an approval-gated action.
- **Multi-agent** work: an orchestrator and role agents sharing task state in the ledger.
- **Software factory**: Linear, Jira and GitLab adapters, CI/CD integration, analytics views and
  evaluation feedback jobs.

## Not yet scheduled

- Adapter and plugin discovery through package entry points, with exported contract suites.
- `nvrn shell` and `nvrn upgrade`.
- Agents specified in natural language, evaluation integration, requirement-to-test traceability.
- Partial approval and plan editing.
- Slack and email notifiers, a web admin dashboard, multi-tenancy, message brokers, Docker and
  Kubernetes templates.
