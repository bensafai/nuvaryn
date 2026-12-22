# Guide: GitHub issue triage

The reference application triages new GitHub issues. When an issue is opened or edited, the agent
reads the repository's labels and open issues, then proposes labels, a priority, possible
duplicates and a short comment. A maintainer approves the plan, and only then does Nuvaryn add the
labels and post the comment.

It is small on purpose, but it exercises everything that matters: signed webhooks, work items,
read-only tools, output validation, approval, an `idempotent` and a `reconcilable` executor, and
the self-trigger guard. [The path of one event](../diagrams/lifecycle.md#the-path-of-one-event) shows
the whole flow in one diagram.

## Create it

Until the first release, run `nvrn` from a checkout, as in the [Quickstart](../quickstart.md):

```text
git clone https://github.com/bensafai/nuvaryn.git
uvx --from ./nuvaryn nvrn init triage --example github-triage --no-input
cd triage
uv run pytest
```

The generated tests run the whole flow offline against a fake GitHub: a signed `issues.opened`
webhook, a run with a fake model, approval, labels and comment written with the write token only,
and a lost response on the comment that is resolved by reconciliation instead of a second post.
Two more tests feed back webhooks authored by the bot itself and check that they start nothing.

## What you get

```text
app/agents/triage.py              agent, plan schema, read tools, output validator, contract
tests/test_triage.py              offline end-to-end tests
tests/fixtures/*.json             recorded webhook payloads
nuvaryn.toml                      roles default and triage, agents hello and triage
.env.example                      webhook secret, two GitHub tokens, bot login
```

## Two tokens, two jobs

The example needs two GitHub tokens, and they must be different:

- `read_token` goes into the agent's dependencies. The agent's tools can list labels, read issues
  and list comments. The read client has no write method at all.
- `write_token` reaches only the executors, after approval. The agent never sees it.

Even if a malicious issue convinced the model to "post a comment", it has no tool that could do so.
The worst it can do is put a bad action into a plan, which a person then reads before approving.

```text
NUVARYN_INGESTION__SOURCES__GITHUB={"github.com": {"secrets": ["<your webhook secret>"]}}
NUVARYN_INTEGRATIONS__GITHUB={"github.com": {"read_token": "<read-only token>", "write_token": "<issues write token>"}}
NUVARYN_INGESTION__BOT_IDENTITIES={"github:github.com": ["<your bot login>"]}
```

These three go in the environment as JSON because their keys contain dots (`github.com`). The bot
login is the account that owns the write token.

## The plan

```text
TriagePlan
  conclusion   one sentence for the reviewer
  priority     p0 | p1 | p2 | p3          (edit the Literal to change the set)
  duplicates   up to 5 issue references
  actions      github_labels  {repo, number, labels}     idempotent
               github_comment {repo, number, body}       reconcilable, body up to 4,000 chars
```

An output validator checks the plan against GitHub before it is accepted: every label must exist in
the repository, and every duplicate must be a real issue. If not, the model gets a retry with the
reason, within the contract's request limit.

## Prompt injection

Issue titles and bodies are written by strangers. Nuvaryn passes event payloads to the model inside
a block with a random boundary that the text cannot forge, and the agent's instructions say that the
content is data. The bundled `issues_opened.json` fixture contains an injection attempt on purpose.
The real defence is structural, though: read-only tools, a typed plan, validation, and a human
approval in front of every write.

## Connecting a real repository

1. Create the bot account's write token with the "Issues: read and write" permission, and a
   separate read-only token.
2. Fill `.env` from `.env.example` and set the model of the `triage` role in `nuvaryn.toml`.
3. Run `uv run nvrn migrate`, then `uv run nvrn dev` on a host GitHub can reach. If `api.port` is
   in use, `nvrn dev` listens on the next free port and logs it: point your tunnel or proxy there.
4. In the repository settings, add a webhook to `https://<host>/webhooks/github/github.com` with
   content type `application/json`, your secret, and the "Issues" event.
5. Open an issue. Then `uv run nvrn approvals list` shows the proposed plan.

## Self-triggering

When the executor adds a label or posts a comment, GitHub sends webhooks about it. They are signed
correctly and they describe the same issue, so without protection the agent would triage its own
work forever. Their actor is the bot login from `ingestion.bot_identities`, so the dispatcher marks
them `dropped_self_authored` before any agent sees them. The self-trigger test runs a simulated day of
issues with every write echoed back and checks that zero runs come from bot events.
