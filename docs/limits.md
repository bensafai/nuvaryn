# Known limits

Four limits follow from how Nuvaryn is built. Each is deliberate and each is tested where it can be.

## Unsupported upstream capabilities

pydantic-ai offers features that would run a second control system next to the ledger: a different
place that decides what is durable, what is approved or what may be spent. Two systems that both
believe they own a run will eventually disagree, so registration rejects them:

| Capability | Why it is refused | Code |
|---|---|---|
| Durable execution (`TemporalDurability`, `DBOSDurability`, `PrefectDurability`, `HatchetDurability`, any `BaseDurabilityCapability`) | The ledger already owns retries, leases and recovery. | NVR-A003 |
| `SpendLimits` | Budgets are enforced by the metering layer against the ledger, across processes. | NVR-A003 |
| `StepPersistence` (pydantic-ai-harness), and step persistence in any other capability | Run state lives in the ledger only. A run resumed from a second store could bypass leases and fencing. | NVR-A003 (by class name) |
| `WrapUpAtLimits` (pydantic-ai-harness) | Limits end a run through the metering layer and the ledger, with a recorded failure reason. | NVR-A003 |
| Tools with `requires_approval=True`, `ApprovalRequiredToolset`, `ExternalToolset`, `HandleDeferredToolCalls` | Approval happens on the whole plan, after the run, not on single tool calls during it. | NVR-A004 |
| `DeferredToolRequests` in the output type | Same reason. The output must be the plan. | NVR-A004 |

Everything else about the agent is yours: instructions, tools, toolsets, output validators, other
capabilities, history processors.

## Calls outside the metered path

Budget guarantees cover exactly two kinds of calls: inference requests made by the agent through the
model Nuvaryn gives it, and embeddings made through the framework's embedder. If a tool or a
dependency calls a provider SDK directly, for example to summarise a file with its own client, that
call is invisible to the metering layer. It is not reserved, not counted and not capped. It is
outside every budget guarantee.

## Computed cost and the invoice

The daily cap is enforced on cost that Nuvaryn computes from token counts and a price table: the
`genai-prices` snapshot plus your overrides, or `budget.fallback_price`. That number can differ from
your provider's invoice, because of price changes after the snapshot, provider-side rounding,
cached-token discounts, or tokens the provider counts differently. Cache reads are charged at the full
input price and cache writes at the longest retention the snapshot knows, so both usually err on the
high side. OpenAI's 12-hour cache costs more than the snapshot says: with it, set
`cache_write_per_mtok` for the model. Calls priced with the fallback
are marked as estimates in their call records. Treat the cap as a guard rail measured in Nuvaryn's
own units, and keep a spending limit with the provider as well.

## Residual pre-send window

Fencing tokens stop a paused worker from writing to the ledger after its lease was taken over.
Executors go further: in the transaction that records the attempt they re-check their token, and
right before the request they check on the local monotonic clock that at least
`executor.call_timeout_s` of their lease remains. If not, they stop without sending.

One window remains. If a worker passes that last check and then freezes for longer than the call
timeout before its request leaves the machine, another worker may have reclaimed the execution in
the meantime, and both requests can reach the external service. The ledger cannot prevent this,
because it happens entirely outside it. The reclaiming worker sees an attempt without a receipt and
treats it as an ambiguous outcome: `idempotent` actions resend with the same key, `reconcilable`
actions look before they resend, and `unsafe` actions stop for a person. Keep
`executor.call_timeout_s` well below `worker.lease_s` to keep the window small.

## Partly executed plans

A plan is approved as a whole but executed action by action. If a later action fails, the earlier ones
have already happened, and Nuvaryn does not undo them. `nvrn executions list` and `nvrn runs show`
tell you where a plan stopped.
