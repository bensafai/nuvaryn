# Reliability and safety in four diagrams

One diagram for each of the four hard problems of an unattended agent. Back to
[all diagrams](../diagrams.md).

## A crash between sending and knowing

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/crash-safe-send-dark.svg">
  <img src="../assets/diagrams/crash-safe-send-light.svg" alt="A crash between sending and knowing: Did the request arrive? The effect class of the action says what is safe to do next.">
</picture>

The top row is the problem. Nuvaryn writes down that it is about to send, sends, and then the
process dies. After the restart there is an attempt without a receipt, which means the outcome is
unknown.

What is safe now depends on the action, so you declare its effect class. Adding a label twice does
no harm. A comment can be looked up by its hidden marker. An email can be neither repeated nor
looked up, so Nuvaryn stops and asks. An action without a declared class counts as `unsafe`.

More: [effect classes](../concepts/effect-classes.md).

## Two workers, one run

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/lease-fencing-dark.svg">
  <img src="../assets/diagrams/lease-fencing-light.svg" alt="Two workers, one run: A worker that wakes up too late cannot overwrite the work of its successor.">
</picture>

A crashed worker is the easy case, because it stays silent. The hard case is a worker that was only
frozen and still believes it owns the run.

A lease decides who may work: when A stops renewing it, B may take over after 120 seconds by
default. A fencing token decides who may write: each claim raises the number, and every write must
carry the current one. When A wakes up with token 1, its write matches no row, and A stops.

More: [the ledger](../concepts/ledger.md#fencing-tokens-what-happens-to-the-worker-that-was-only-asleep).

## How the budget cap is enforced

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/budget-protocol-dark.svg">
  <img src="../assets/diagrams/budget-protocol-light.svg" alt="How the budget cap is enforced: Reserve before the run, meter before each request, settle at the end.">
</picture>

Three steps, and the first two happen before money is spent. *Reserve* compares the worst case of
the whole run with the day. *Meter* compares the worst case of each request with the reservation.
*Settle* books the real cost and frees the rest.

A cost that is unknown counts at its worst case, so a crash can make the books too high but never
too low.

More: [budgets](../concepts/budgets.md), and [known limits](../limits.md) for how computed cost
differs from the invoice.

## Trust boundaries

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/trust-boundaries-dark.svg">
  <img src="../assets/diagrams/trust-boundaries-light.svg" alt="Trust boundaries: Hostile text can reach the model. It cannot reach the token that writes.">
</picture>

Each column is one way across the border between the outside and your processes, labelled with what
guards it. Compare the dashed boxes: the part that reads hostile text has no write token, and the
part with the write token accepts only approved actions.

Read the bottom line too. Nuvaryn does not protect you from malicious code in your own project, from
a compromised host, or from approvals given without reading.

More: [threat model](../threat-model.md).

## Next

The [learning path](../learn.md) links each of these patterns to its code and to the test that
proves it.
