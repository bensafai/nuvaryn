# FAQ

**Do I need an API key to try it?**
No. The test profile runs everything offline with a stand-in model. You need a key only when you
want real answers.

**Is my agent locked into Nuvaryn?**
No. Your agent is a plain `pydantic_ai.Agent`. Nuvaryn never subclasses or wraps it, and the
contract only points at it by dotted path. You can run the same agent without Nuvaryn.

**Can an agent ever change something without approval?**
Not through Nuvaryn. LLM-reachable tools must be read-only, tools that ask for approval are
rejected at registration (`NVR-A004`), and executors only run actions of an approved plan. If you
hand your agent a tool that writes on its own, you have stepped outside that guarantee.

**What happens if the worker crashes in the middle of a run?**
Its lease expires and another claim continues the run. The budget reservation settles at actual
cost plus the worst case of any open call. If the crash hit during an executor call, the attempt
without a receipt tells the next worker to retry, reconcile or escalate, depending on the effect
class.

**What if two people approve and reject at the same time?**
Exactly one decision wins, the other gets a clear refusal (`409` from the API, exit code 6 from the
CLI). This is tested with 1,000 conflicting pairs.

**Can I auto-approve?**
Phase 1 requires a human decision for every plan with actions. A plan without actions ends as
`completed_noop` and needs nothing.

**Why can't I use the DBOS or Temporal capability of pydantic-ai in a contract?**
Because the ledger already is the durable record of the run. A second durability layer would keep
its own state, and after a crash the two could disagree about what happened. Registration rejects
these capabilities with `NVR-A003`.

**Which model providers are supported?**
OpenAI, Anthropic, Google and any OpenAI-compatible endpoint (for example a local server), each
through its pydantic-ai extra. Roles can chain several providers with fallback.

**How accurate is the cost tracking?**
Cost is computed from token usage and a price snapshot, with overrides in settings. It is close
but can differ from your invoice. The daily cap is enforced on the computed value, conservatively,
by reserving each run's worst case up front.

**SQLite or PostgreSQL?**
Start with SQLite. Move to PostgreSQL when you need more than one worker process or separate hosts.
The guarantees are the same, only throughput and topology change.

**How do I stop the agent reacting to its own comments?**
List your bot's login in `ingestion.bot_identities`. Events it authored are dropped before
dispatch. The self-trigger test simulates a full day of such echoes.

**Is Windows supported?**
The code handles Windows signals (`CTRL_BREAK_EVENT`) and paths. The full CI matrix on Windows is
still open, so treat Windows as untested for now.
