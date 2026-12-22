# Budgets

An agent that wakes up by itself can also spend money by itself. Nuvaryn treats the daily budget as
a hard cap: it refuses a request that *could* exceed the cap, instead of noticing afterwards that
it did.

## Two numbers you must set

- `budget.daily_cap_usd` in settings. There is no default. A budget day starts at midnight in
  `budget.timezone`.
- `limits.worst_case_usd` in each contract: the most a single run attempt may cost.

## Reserve, meter, settle

1. **Reserve.** When a worker claims a run, it reserves the run's worst case from today's budget
   in the same transaction as the claim. The reservation is one conditional update:
   `spent + reserved + worst_case <= cap`. If it does not fit, the run becomes `budget_blocked` and
   waits for the next day or for other runs to settle. A run whose worst case is above the whole
   daily cap, for example after you lowered the cap, could never start. It ends `failed_limit` with
   the reason `worst_case_exceeds_daily_cap`, so it does not hold up the runs behind it.
2. **Meter.** Every model request goes through a metering layer. Before sending, it computes the
   request's worst-case cost from the input size and the output ceiling, and writes an open call
   record. If the open and closed call records together would exceed the run's reservation, the
   request is refused and the run ends `failed_limit`.
3. **Settle.** When the run ends, the reservation is released and the actual cost is booked. A run
   that crashed is settled by the next worker at actual cost plus the worst case of any request
   still open.

At no moment does `spent + reserved` exceed the cap. The concurrency tests check this with ten
worker processes on PostgreSQL and ten concurrent runs in one process on SQLite.

## The output ceiling

The worst case of a request depends on how many tokens the model may produce. Every request carries
`max_output_tokens_per_request` from the contract as its output limit. A model entry that cannot
enforce such a limit is refused before sending (`CeilingUnenforceable`), because its worst case
would be unbounded.

## Prices

Costs are computed from the price snapshot of the pinned `genai-prices` package. You can override
or add prices per provider and model in settings, in USD per million tokens:

```toml
[models.prices.openai.gpt-5-mini]
input_per_mtok = "0.25"
output_per_mtok = "2.00"
```

A model missing from both uses `budget.fallback_price`. Without a fallback price, the request is
refused. All amounts are stored as integer nanodollars, so rounding never drifts.

Computed cost is an estimate of the provider's invoice, not the invoice itself. See
[Known limits](../limits.md#computed-cost-and-the-invoice).

## Safe defaults

`budget.breaker_enabled` is one of the safe defaults. Setting it to `false` logs a warning at every
start. In Phase 1 it has no further effect: the reservation and metering checks above always apply
and cannot be switched off.
