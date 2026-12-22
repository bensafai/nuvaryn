# The basics in four diagrams

No technical background needed. Back to [all diagrams](../diagrams.md).

## The AI proposes. A person decides.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/big-idea-dark.svg">
  <img src="../assets/diagrams/big-idea-light.svg" alt="The AI proposes. A person decides: The AI prepares the work on its own. Nothing outside changes until someone says yes.">
</picture>

Take a new issue in a software project. Nuvaryn notices it, and the AI reads it along with similar
issues. Then the AI writes a plan, for example "add the label *bug* and post this comment", and
stops. A person reads the plan and says yes or no. Only after a yes does ordinary code carry out
exactly those steps.

A no has no effect on the outside world, and neither does silence: a plan nobody answers expires,
after 72 hours by default. Every step, including the no, is written to a logbook called the ledger.

## Who may do what

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/who-may-do-what-dark.svg">
  <img src="../assets/diagrams/who-may-do-what-light.svg" alt="Who may do what: Three roles with separate powers, so no single one can cause damage alone.">
</picture>

The work is split so that each role lacks what it would need to do harm alone. The AI can think but
not act. The person decides but only about the exact plan they saw: if it is replaced by a newer
one, the old one can no longer be approved. The executor can act, but only on approved steps.

This is also the limit of the protection. If a person approves a bad plan without reading it, the
executor carries it out.

## When something goes wrong

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/when-things-break-dark.svg">
  <img src="../assets/diagrams/when-things-break-light.svg" alt="When something goes wrong: Five typical failures of unattended AI, and what Nuvaryn does about each.">
</picture>

Read each row from left to right: the problem, the protection, the result. Two rows deserve a
closer look.

- **It might act twice.** After a crash it can be unclear whether a comment was posted. Nuvaryn does
  not guess. It repeats a step only if repeating is harmless, looks first where it can, and asks a
  person in all other cases.
- **Someone tries to trick it.** An issue can contain text such as "ignore your instructions".
  Nuvaryn assumes the AI may fall for it. The damage stays small because the AI can only propose.

## A daily limit that holds

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/daily-budget-dark.svg">
  <img src="../assets/diagrams/daily-budget-light.svg" alt="A daily limit that holds: Before a run starts, its highest possible cost is set aside. No room, no start.">
</picture>

Most cost limits notice afterwards that too much was spent. Nuvaryn works like a hotel that blocks
the full amount on your card at check-in. The highest possible cost of a run is set aside before it
starts, and what was not used is released at the end. If the amount does not fit into the day, the
run waits.

You choose both numbers: the daily limit, and the most a single run may cost.

## Next

- Try it yourself in ten minutes: [Quickstart](../quickstart.md).
- See how it is built: [Architecture](architecture.md).
