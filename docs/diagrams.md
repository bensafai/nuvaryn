# Nuvaryn in diagrams

Eighteen diagrams on four pages, from the basic idea down to the database tables. Start with this
one:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/big-idea-dark.svg">
  <img src="assets/diagrams/big-idea-light.svg" alt="The AI proposes. A person decides: The AI prepares the work on its own. Nothing outside changes until someone says yes.">
</picture>

## Where to go next

| Page | Read it if you want to know | Background needed |
|---|---|---|
| [The basics](diagrams/basics.md) | what Nuvaryn does, who may do what, and what happens when something goes wrong | none |
| [Architecture](diagrams/architecture.md) | what you write yourself, which processes run, how the package and the database are built | some Python |
| [Lifecycle](diagrams/lifecycle.md) | what happens to an event, a run, an approval and an execution, step by step | some Python |
| [Reliability and safety](diagrams/reliability.md) | how crashes, two workers, runaway cost and hostile input are handled | the lifecycle page |

## Every diagram

| Diagram | Question it answers |
|---|---|
| [The AI proposes. A person decides.](diagrams/basics.md#the-ai-proposes-a-person-decides) | What is the idea? |
| [Who may do what](diagrams/basics.md#who-may-do-what) | Can one part cause damage alone? |
| [When something goes wrong](diagrams/basics.md#when-something-goes-wrong) | What about crashes, cost and tricks? |
| [A daily limit that holds](diagrams/basics.md#a-daily-limit-that-holds) | Can it spend more than I allow? |
| [What you write, what Nuvaryn does](diagrams/architecture.md#what-you-write-what-nuvaryn-does) | How much code is mine? |
| [System context](diagrams/architecture.md#system-context) | What does it talk to? |
| [Processes and the ledger](diagrams/architecture.md#processes-and-the-ledger) | What runs in production? |
| [Inside the package](diagrams/architecture.md#inside-the-package) | Where does which code live? |
| [The ledger schema](diagrams/architecture.md#the-ledger-schema) | What is stored? |
| [Two ways to run it](diagrams/architecture.md#two-ways-to-run-it) | SQLite or PostgreSQL? |
| [The path of one event](diagrams/lifecycle.md#the-path-of-one-event) | What happens from webhook to comment? |
| [What happens to an incoming event](diagrams/lifecycle.md#what-happens-to-an-incoming-event) | Why did my event start no run? |
| [Run lifecycle](diagrams/lifecycle.md#run-lifecycle) | What does this run state mean? |
| [Approval and execution lifecycle](diagrams/lifecycle.md#approval-and-execution-lifecycle) | What happens after I approve? |
| [A crash between sending and knowing](diagrams/reliability.md#a-crash-between-sending-and-knowing) | Will it post twice? |
| [Two workers, one run](diagrams/reliability.md#two-workers-one-run) | What if a worker wakes up late? |
| [How the budget cap is enforced](diagrams/reliability.md#how-the-budget-cap-is-enforced) | Why does the cap hold? |
| [Trust boundaries](diagrams/reliability.md#trust-boundaries) | What can a hostile issue reach? |

## Colours

A colour means the same in every diagram.

| Colour | Meaning |
|---|---|
| Blue | comes from outside |
| Violet | the AI and its cost |
| Amber | a person who decides |
| Green | an approved action or a success |
| Grey | stored or neutral |
| Red | a refusal or a failure |

The images follow the light or dark mode of your system. `scripts/gen_diagrams.py` draws them.
