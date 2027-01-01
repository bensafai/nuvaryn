# Threat model (Phase 1)

This page states what Nuvaryn defends against and what it does not. Read it before you connect an
agent to anything that matters.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/trust-boundaries-dark.svg">
  <img src="assets/diagrams/trust-boundaries-light.svg" alt="Trust boundaries: Hostile text can reach the model. It cannot reach the token that writes.">
</picture>

## What Nuvaryn protects against

**Model misbehaviour, including prompt injection through untrusted input.** Issue bodies, emails
and web pages can contain instructions aimed at the model. Nuvaryn assumes the model may follow
them, and limits what following them can achieve:

- Tools the model can call are read-only. Write credentials are never in the agent's dependencies.
- The model's output is a typed plan, validated against its schema and your output validators.
- Every plan with actions waits for a person, who approves it by its hash.
- Executors run only approved actions and check preconditions right before sending.
- Untrusted content reaches the model inside a randomly delimited block that the content cannot
  close early.
- Hard limits cap requests, tool calls, tokens, wall time and money per run and per day.
- Events caused by the bot's own writes are dropped, so an agent cannot trigger itself.

**Developer mistakes.** Registration refuses contracts that would weaken these properties: a tool
that asks for approval mid-run, durable-execution or spend-limit capabilities that would run a
second control system, a plan type that does not match the contract, or settings that loosen a
contract's limits. Secrets are refused in `nuvaryn.toml` and redacted in output.

**Duplicate and lost work.** Leases, fencing tokens, attempt records and effect classes make crashes
and restarts safe, within the limit described in [Known limits](limits.md#residual-pre-send-window).

## What Nuvaryn does not protect against

**Malicious or compromised project code, plugins or dependencies.** Your agents, executors, hooks
and every installed package run in the same Python process with the same operating-system
permissions as Nuvaryn. Code in that process can read environment variables, open the ledger,
import the write client or call a provider directly. Nuvaryn is not a sandbox and is not a security
boundary against such code. Review dependencies as you would for any server application.

**A compromised host or database.** Anyone who can write to the ledger can approve plans by writing
rows. Protect the database and the machine. The CLI needs that access, so everyone who can run
`nvrn approvals approve` against the ledger can approve, and the name it records is what their machine
says. Use the control API with one token per person when you need to know who decided.

**A wrong effect class.** The class is a promise by the author of the executor. If an action that adds
something new each time is declared `idempotent`, a retry can do it twice.

**Secrets inside untrusted text.** Only the secrets from your settings are removed from stored errors
and logs. If someone pastes a token into an issue, it is shown to the approver as it was written.

**Approvers who do not read.** The approval gate puts a person in front of every write. It cannot
make that person careful.

## Credentials

- The agent receives read clients only. The GitHub write token reaches executor adapters only.
- Control API tokens have a scope, `read` or `approve`, and each token's name is recorded as the
  decider. Tokens are compared in constant time.
- Webhook secrets, API keys, tokens and the database password are secret settings: never read from
  `nuvaryn.toml`, printed as `**********`, and kept out of the ledger, logs and traces. A canary test
  checks this for every secret setting.
