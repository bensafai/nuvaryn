"""Generate the light and dark SVGs in docs/assets/diagrams/.

Usage: uv run python scripts/gen_diagrams.py
tests/docs/test_examples.py fails when the committed files drift from this script. The pages that
show and explain the diagrams, docs/diagrams.md and docs/diagrams/, are written by hand.

A colour has one meaning in all diagrams, see THEMES in diagram_canvas.py. Coordinates are
explicit, on a 1200 wide canvas.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from diagram_canvas import THEMES, Canvas

DOCS = Path(__file__).resolve().parents[1] / "docs"


@dataclass(frozen=True, slots=True)
class Diagram:
    slug: str
    title: str
    claim: str  # one sentence: what the reader should take away
    height: int
    draw: Callable[[Canvas], None]


# --- For everyone ---------------------------------------------------------------------------


def big_idea(c: Canvas) -> None:
    cards = [
        ("trigger", "bolt", "Something happens", ["A new issue, a set", "time, or a request"]),
        (
            "agent",
            "spark",
            "The AI looks into it",
            ["It reads what it needs.", "It changes nothing."],
        ),
        ("agent", "plan", "It writes a plan", ["A list of exactly what", "it would like to do"]),
        ("human", "person", "A person decides", ["Yes or no to", "exactly this plan"]),
        ("executor", "gear", "Code carries it out", ["Step by step, with", "a receipt for each"]),
    ]
    for i, (tone, icon, title, lines) in enumerate(cards):
        x = 48 + i * 226
        c.box(x, 130, 200, 190, title, lines, tone=tone, icon=icon)
        if i < 4:
            c.edge((x + 200, 225), (x + 226, 225), tone=cards[i + 1][0], pulse=True)
        if i != 3:
            c.edge((x + 100, 320), (x + 100, 480), dashed=True)
    c.box(726, 370, 200, 60, "Nothing happens", tone="danger", size=17)
    c.edge((826, 320), (826, 370), tone="danger")
    c.label(842, 350, "no, or no answer", anchor="start", tone="danger")
    c.edge((826, 430), (826, 480), dashed=True)
    c.box(
        48,
        480,
        1104,
        96,
        "The ledger: a logbook that is always up to date",
        ["Every step is written down. After a crash, the next worker reads it and carries on."],
        size=20,
    )


def who_may(c: Canvas) -> None:
    columns = [
        (
            "agent",
            "spark",
            "The AI",
            ["Read issues and comments", "Think and compare", "Propose a plan"],
            ["Post, change or delete", "Approve its own plan", "Hold a key that can write"],
        ),
        (
            "human",
            "person",
            "The person",
            ["See the plan beforehand", "Approve or reject it", "Settle unclear cases"],
            ["Approve a changed plan", "Decide twice", "Approve after the deadline"],
        ),
        (
            "executor",
            "gear",
            "The executor (code)",
            ["Do the approved steps", "Check the situation first", "Write a receipt"],
            ["Act without approval", "Add steps of its own", "Skip the logbook"],
        ),
    ]
    for i, (tone, icon, title, can, cannot) in enumerate(columns):
        x = 48 + i * 388
        c.group(x, 130, 328, 410, "", tone)
        c.icon(icon, x + 24, 152, tone, 34)
        c.text(x + 72, 176, title, size=20, weight=700, tone=tone)
        c.text(x + 24, 226, "Can", size=16, weight=600, tone="muted")
        c.text(x + 24, 390, "Cannot", size=16, weight=600, tone="muted")
        for j, line in enumerate(can):
            c.icon("check", x + 24, 240 + j * 38, "executor", 22)
            c.text(x + 58, 257 + j * 38, line, size=17)
        for j, line in enumerate(cannot):
            c.icon("cross", x + 24, 404 + j * 38, "danger", 22)
            c.text(x + 58, 421 + j * 38, line, size=17)
        if i < 2:
            word = ("plan", "yes")[i]
            c.edge((x + 328, 335), (x + 388, 335), tone=columns[i + 1][0], pulse=True)
            c.text(x + 358, 322, word, size=16, weight=600, tone=columns[i + 1][0], anchor="middle")


def when_things_break(c: Canvas) -> None:
    rows = [
        ("crash", "It crashes halfway", ["Every step was written", "down before it started"],
         ["The next worker carries on.", "No work is lost."]),
        ("repeat", "It might act twice", ["A note before sending,", "a receipt after"],
         ["No receipt? It repeats only if", "harmless, looks first, or asks."]),
        ("coin", "It could spend too much", ["Money is set aside", "before each run starts"],
         ["Over the daily limit,", "new runs wait."]),
        ("mask", "Someone tries to trick it", ["Text from strangers is marked,",
         "the AI has no write access."],
         ["At worst it proposes a bad", "plan. A person can say no."]),
        ("echo", "It reacts to itself", ["It recognises its own", "comments and changes"],
         ["They are ignored.", "No endless loop."]),
    ]  # fmt: skip
    for x, head in ((48, "What can go wrong"), (430, "What protects you"), (812, "What happens")):
        c.text(x + 4, 140, head, size=17, weight=600, tone="muted")
    for i, (icon, danger, guard, result) in enumerate(rows):
        y = 158 + i * 98
        c.box(48, y, 340, 80, "", tone="danger")
        c.icon(icon, 68, y + 24, "danger", 32)
        c.text(118, y + 46, danger, size=18, weight=650)
        c.edge((388, y + 40), (430, y + 40))
        c.box(430, y, 340, 80, "", tone="ledger")
        c.edge((770, y + 40), (812, y + 40))
        c.box(812, y, 340, 80, "", tone="executor")
        for x, lines in ((450, guard), (832, result)):
            for j, line in enumerate(lines):
                c.text(x, y + 34 + j * 24, line, size=17)


def daily_budget(c: Canvas) -> None:
    scenes = [
        ("Morning", 6, 4, "A new run may cost up to $2. It fits, so it starts.", "executor"),
        ("Evening", 15, 4, "Only $1 is free. The next $2 run has to wait.", "danger"),
        ("A run ends", 15.5, 2, "It used $0.50 of its $2. The waiting run fits again.", "executor"),
    ]
    scale = 1104 / 20
    for x, tone, share, word in (
        (48, "ledger", 0.55, "already spent"),
        (208, "agent", 0.45, "set aside for running runs"),
        (468, "ledger", 0.06, "free"),
    ):
        c.bar(x, 122, 20, 20, tone, share, 4)
        c.text(x + 30, 138, word, size=16)
    for i, (name, spent, held, result, tone) in enumerate(scenes):
        y = 200 + i * 150
        c.text(48, y, name, size=20, weight=700)
        c.text(1152, y, result, size=17, anchor="end", weight=600, tone=tone)
        parts = (
            ("ledger", spent, 0.55),
            ("agent", held, 0.45),
            ("ledger", 20 - spent - held, 0.06),
        )
        x = 48.0
        for part_tone, usd, share in parts:
            c.bar(x, y + 16, usd * scale, 60, part_tone, share, 8)
            c.text(
                x + usd * scale / 2,
                y + 53,
                f"${usd:.2f}".removesuffix(".00"),
                size=20,
                weight=700,
                anchor="middle",
            )
            x += usd * scale
        c.text(1152, y + 100, "daily limit $20", size=15, tone="muted", anchor="end")
    c.text(
        48,
        632,
        "Example amounts. You set the daily limit and the most a single run may cost.",
        size=16,
        tone="muted",
    )


# --- For developers -------------------------------------------------------------------------


def what_you_write(c: Canvas) -> None:
    rows = [
        ("trigger", "Trigger", "webhook event type, cron or manual",
         ["triggers, work_key,", "guard"],
         "Ingestion", "verifies, deduplicates, queues one run"),
        ("agent", "Agent", "a plain pydantic-ai Agent",
         ["agent, model_role,", "deps_factory, reads"],
         "Runner", "adds metered model, limits, read clients"),
        ("agent", "Plan type", "a Pydantic model with typed actions", ["plan_schema"],
         "Validation", "checks, hashes and freezes the plan"),
        ("ledger", "Limits", "requests, tokens, time, worst-case USD", ["limits"],
         "Budget", "reserves the worst case before a run"),
        ("human", "Nothing", "the approval gate is built in", ['approval: "required"'],
         "Approvals", "waits for a decision in CLI or API"),
        ("executor", "Executor", "check_preconditions, send, reconcile",
         ["actions: executor,", "effect_class"],
         "Executor loop", "leases, attempts, receipts, retries"),
    ]  # fmt: skip
    heads = ((48, "You write"), (440, "You declare in the AgentContract"), (838, "Nuvaryn does"))
    for x, head in heads:
        c.text(x + 4, 140, head, size=17, weight=600, tone="muted")
    c.group(428, 152, 342, 554, "", "ledger")
    for i, (tone, yours, detail, fields, theirs, does) in enumerate(rows):
        y = 166 + i * 90
        c.box(48, y, 330, 74, yours, [detail], tone=tone, align="start", dashed=yours == "Nothing")
        c.edge((378, y + 37), (444, y + 37), tone=tone)
        c.box(444, y + 7, 310, 60, "", tone="ledger")
        for j, field in enumerate(fields):
            line_y = y + 42 + (j * 21 - 10 if len(fields) == 2 else 0)
            c.text(599, line_y, field, size=15, weight=600, mono=True, anchor="middle")
        c.edge((754, y + 37), (838, y + 37), tone=tone, pulse=True)
        c.box(838, y, 314, 74, theirs, [does], tone=tone, align="start", line_size=15)


def system_context(c: Canvas) -> None:
    c.box(
        48,
        124,
        300,
        150,
        "Developer",
        ["writes the agent, plan", "type and executors"],
        tone="ledger",
        icon="person",
        kind="Person",
    )
    c.box(
        450,
        124,
        300,
        150,
        "Reviewer",
        ["approves or rejects", "every plan"],
        tone="human",
        icon="person",
        kind="Person",
    )
    c.box(
        852,
        124,
        300,
        150,
        "Operator",
        ["runs it, sets budgets,", "settles unclear cases"],
        tone="ledger",
        icon="person",
        kind="Person",
    )
    c.box(
        48,
        430,
        230,
        150,
        "GitHub",
        ["sends events, holds", "issues and comments"],
        tone="trigger",
        kind="External system",
    )
    c.box(
        440,
        410,
        320,
        190,
        "Your Nuvaryn application",
        [
            "Turns events into plans, waits",
            "for approval, then acts. Keeps",
            "all state in one SQL database.",
        ],
        tone="text",
        size=21,
        kind="Software system",
    )
    c.box(
        922,
        430,
        230,
        150,
        "Model provider",
        ["OpenAI, Anthropic,", "Google or compatible"],
        tone="agent",
        kind="External system",
    )
    c.box(
        180,
        720,
        330,
        110,
        "Your other systems",
        ["only through executors you write"],
        tone="trigger",
        kind="External system",
        dashed=True,
    )
    c.box(
        690,
        720,
        330,
        110,
        "Tracing backend",
        ["OpenTelemetry, off by default"],
        tone="ledger",
        kind="External system",
        dashed=True,
    )
    c.edge((278, 475), (440, 475), tone="trigger", pulse=True)
    c.label(359, 462, "webhooks, HTTPS", tone="trigger")
    c.edge((760, 505), (922, 505), tone="agent", pulse=True)
    c.label(841, 492, "prompts, HTTPS", tone="agent")
    c.edge((600, 274), (600, 410), tone="human", pulse=True)
    c.label(600, 334, "decides on the exact plan", tone="human")
    c.label(600, 358, "CLI or control API", tone="human")
    c.edge((440, 535), (278, 535), tone="executor", pulse=True)
    c.label(359, 559, "reads, writes, REST", tone="executor")
    c.edge((198, 274), (198, 370), (490, 370), (490, 410))
    c.label(330, 375, "builds and tests, nvrn")
    c.edge((1002, 274), (1002, 370), (710, 370), (710, 410))
    c.label(870, 375, "operates, nvrn CLI")
    c.edge((520, 600), (520, 660), (345, 660), (345, 720), tone="executor", dashed=True)
    c.label(432, 665, "after approval", tone="executor")
    c.edge((680, 600), (680, 660), (855, 660), (855, 720), dashed=True)
    c.label(768, 665, "run spans, OTLP")
    c.text(48, 868, "Dashed: optional, or yours to build.", size=16, tone="muted")


def containers(c: Canvas) -> None:
    c.box(322, 120, 385, 66, "Reviewer and operator", tone="human", kind="Person", size=17)
    c.group(300, 226, 630, 676, "Your Nuvaryn application", anchor="end")
    c.box(
        48,
        290,
        130,
        580,
        "GitHub",
        ["events,", "issues,", "comments"],
        tone="trigger",
        kind="External",
    )
    c.box(
        1010,
        676,
        142,
        170,
        "Model",
        ["OpenAI,", "Anthropic,", "Google"],
        tone="agent",
        kind="External",
    )
    c.box(
        322,
        290,
        184,
        116,
        "nvrn serve",
        ["webhooks and", "control API"],
        tone="trigger",
        mono=True,
        size=17,
        kind="FastAPI",
    )
    c.box(
        523,
        290,
        184,
        116,
        "nvrn <command>",
        ["decide, inspect,", "dispatch"],
        tone="human",
        mono=True,
        size=17,
        kind="CLI",
    )
    c.box(
        724,
        290,
        184,
        116,
        "nvrn scheduler",
        ["one event per", "cron tick"],
        tone="trigger",
        mono=True,
        size=17,
        kind="Process",
    )
    c.store(322, 486, 586, 104, "Ledger", ["SQLite or PostgreSQL. The only way the parts talk."])
    c.group(322, 660, 586, 200, "nvrn worker", "ledger")
    c.box(
        336,
        706,
        178,
        140,
        "Executor slots",
        ["4 by default,", "write token,", "no model call"],
        tone="executor",
        size=17,
    )
    c.box(
        526,
        706,
        178,
        140,
        "Housekeeping",
        ["dispatch, expiry,", "catch-up,", "retention"],
        tone="ledger",
        size=17,
    )
    c.box(
        716,
        706,
        178,
        140,
        "Run slots",
        ["4 by default,", "call the agent,", "read token"],
        tone="agent",
        size=17,
    )
    c.edge((178, 348), (322, 348), tone="trigger", pulse=True)
    c.label(238, 335, "signed", tone="trigger")
    c.label(238, 370, "webhook", tone="trigger")
    c.edge((414, 406), (414, 486), tone="trigger", pulse=True)
    c.label(414, 446, "events, decisions", tone="trigger", on="ledger")
    c.edge((615, 706), (615, 590), pulse=True)
    c.label(615, 633, "queues runs", on="ledger")
    c.edge((805, 706), (805, 590), tone="agent", pulse=True)
    c.label(805, 633, "claims, plans, cost", tone="agent", on="ledger")
    c.edge((894, 776), (1010, 776), tone="agent", pulse=True)
    c.label(970, 763, "metered", tone="agent")
    c.label(970, 798, "calls", tone="agent")
    c.edge((414, 186), (414, 290), tone="human")
    c.edge((615, 186), (615, 290), tone="human", pulse=True)
    c.label(426, 214, "HTTPS", anchor="start", tone="human")
    c.label(627, 214, "shell", anchor="start", tone="human")
    c.edge((615, 406), (615, 486), tone="human", pulse=True)
    c.label(615, 446, "decisions", tone="human", on="ledger")
    c.edge((816, 406), (816, 486), tone="trigger")
    c.label(816, 446, "tick events", tone="trigger", on="ledger")
    c.edge((460, 706), (460, 590), tone="executor", pulse=True)
    c.label(460, 633, "claims, receipts", tone="executor", on="ledger")
    c.edge((336, 776), (178, 776), tone="executor", pulse=True)
    c.label(238, 763, "checks,", tone="executor")
    c.label(238, 798, "then writes", tone="executor")
    c.edge((805, 846), (805, 930), (113, 930), (113, 870), tone="agent", dashed=True)
    c.label(600, 935, "agent tools read issues and labels with the read token", tone="agent")
    c.text(48, 974, "An arrow points from the part that starts the exchange. For local work, nvrn "
           "dev runs serve, scheduler and worker in one process.",
           size=16, tone="muted")  # fmt: skip


def modules(c: Canvas) -> None:
    c.group(48, 122, 1104, 122, "Entry points")
    for x, name, does in ((330, "api", "webhooks, control API"), (600, "cli", "nvrn commands"),
                          (870, "runtime", "wires ports to adapters")):  # fmt: skip
        c.box(x, 142, 250, 82, name, [does], mono=True, size=18)
    contexts = [
        ("ingestion", "trigger", ["webhook, scheduler,", "dispatcher"]),
        ("orchestration", "ledger", ["worker, run loop,", "housekeeping"]),
        ("agents", "agent", ["contract, registry,", "runner"]),
        ("routing", "agent", ["roles, metering,", "prices"]),
        ("governance", "human", ["approval service,", "executor loop"]),
    ]
    c.edge((600, 244), (600, 278))
    c.label(616, 266, "call", anchor="start")
    c.group(48, 278, 1104, 250, "Bounded contexts: the rules live here")
    for i, (name, tone, does) in enumerate(contexts):
        x = 68 + i * 214
        c.box(x, 326, 200, 90, name, does, tone=tone, mono=True, size=17, line_size=15)
        c.box(x, 424, 200, 38, "ports.py", tone=tone, mono=True, size=15)
        c.box(x, 470, 200, 38, "domain/, no I/O", tone=tone, mono=True, size=15)
    c.edge((600, 562), (600, 528))
    c.label(616, 550, "implement the ports", anchor="start")
    c.group(48, 562, 1104, 122, "Adapters")
    for x, name, does in ((330, "adapters/ledger", "SQLAlchemy, Alembic"),
                          (600, "adapters/github", "read client, executors"),
                          (870, "adapters/mock", "executor for tests")):  # fmt: skip
        c.box(x, 582, 250, 82, name, [does], mono=True, size=17)
    c.text(48, 722, "Used from everywhere: settings, types and hooks. The agents and routing "
           "contexts call pydantic-ai through its public API.", size=16, tone="muted")  # fmt: skip
    names = [name for name, _, _ in contexts]
    uses = {
        "ingestion": {"orchestration", "agents"},
        "orchestration": {"routing"},
        "agents": {"ingestion", "orchestration", "routing", "governance"},
        "routing": set[str](),
        "governance": {"orchestration"},
    }
    c.text(48, 784, "Which context imports the ports of which", size=19, weight=700)
    for j, name in enumerate(names):
        c.text(290 + j * 130, 824, name, size=15, anchor="middle", mono=True, tone="muted")
    for i, name in enumerate(names):
        y = 838 + i * 40
        c.text(212, y + 23, name, size=15, anchor="end", mono=True)
        for j, other in enumerate(names):
            used = other in uses[name]
            c.bar(
                229 + j * 130, y, 122, 34, "executor" if used else "border", 0.5 if used else 0.12
            )
            if used:
                c.icon("check", 279 + j * 130, y + 6, "text", 22)
            elif i == j:
                c.text(290 + j * 130, y + 23, "itself", size=15, tone="muted", anchor="middle")
    for j, line in enumerate((
        "Row imports column.",
        "Contexts meet only",
        "in ports.py. A test",
        "fails on any other",
        "import path.",
    )):  # fmt: skip
        c.text(916, 860 + j * 28, line, size=17, tone="muted")


def one_event(c: Canvas) -> None:
    lanes = [
        ("GitHub", "trigger"), ("API", "trigger"), ("Dispatcher", "ledger"), ("Ledger", "ledger"),
        ("Run slot", "agent"), ("Model", "agent"), ("Reviewer", "human"), ("Executor", "executor"),
    ]  # fmt: skip
    at = {name: 108 + i * 141 for i, (name, _) in enumerate(lanes)}
    # A step is (from, to, words). A loop is (first step, last step, words).
    phases = [
        ("Receive", "trigger", None, [
            ("GitHub", "API", "signed webhook"),
            ("API", "API", "check the HMAC signature"),
            ("API", "Ledger", "store the event once"),
            ("API", "GitHub", "202 Accepted"),
        ]),
        ("Dispatch", "ledger", None, [
            ("Dispatcher", "Ledger", "read event"),
            ("Dispatcher", "Dispatcher", "own bot? bound? guard?"),
            ("Dispatcher", "Ledger", "queue a run"),
        ]),
        ("Think", "agent", (1, 5, "repeats until the model returns a plan"), [
            ("Run slot", "Ledger", "claim, reserve cost"),
            ("Run slot", "Ledger", "open call record"),
            ("Run slot", "Model", "request"),
            ("Model", "Run slot", "tool call or plan"),
            ("Run slot", "Ledger", "book the cost"),
            ("Run slot", "GitHub", "run the tool: read issues and labels (read token)"),
            ("Run slot", "Ledger", "save plan, settle"),
        ]),
        ("Decide", "human", None, [
            ("Reviewer", "Ledger", "approve with the plan hash (CLI or control API)"),
        ]),
        ("Act", "executor", (0, 4, "once per action, in plan order"), [
            ("Executor", "Ledger", "claim the execution"),
            ("Executor", "GitHub", "check: is the issue still open?"),
            ("Executor", "Ledger", "write the attempt"),
            ("Executor", "GitHub", "add the label or post the comment (write token)"),
            ("Executor", "Ledger", "write the receipt"),
        ]),
        ("Echo", "trigger", None, [
            ("GitHub", "API", "webhook"),
            ("API", "Ledger", "store the event"),
            ("Dispatcher", "Ledger", "own bot: drop"),
        ]),
    ]  # fmt: skip
    pitch = 42
    y = 196
    for phase, tone, loop, steps in phases:
        first = loop[0] if loop else len(steps)
        height = len(steps) * pitch + 28 + (52 if loop else 0)
        c.band(36, y, 1128, height, tone)
        c.text(1154, y + 24, phase, size=16, weight=700, tone=tone, anchor="end")
        if loop:
            top = y + 12 + first * pitch + (8 if first else 18)
            c.frame(48, top, 1062, (loop[1] - first + 1) * pitch + 38, loop[2], tone)
        for j, (src, dst, word) in enumerate(steps):
            sy = y + 40 + j * pitch
            if loop and j >= first:
                sy += 32
            if loop and j > loop[1]:
                sy += 16
            a, b = at[src], at[dst]
            if src == dst:
                c.edge(
                    (a, sy - 12),
                    (a + 26, sy - 12),
                    (a + 26, sy + 6),
                    (a, sy + 6),
                    tone=tone,
                    pulse=True,
                )
                c.label(a + 36, sy + 2, word, anchor="start", tone="text", on=tone)
                continue
            c.edge((a, sy), (b, sy), tone=tone, pulse=True)
            c.label((a + b) / 2, sy - 7, word, tone="text", on=tone)
        y += height + 8
    for name, tone in lanes:
        c.box(at[name] - 60, 122, 120, 48, name, tone=tone, size=16)
        c.line((at[name], 170), (at[name], y - 8), dashed=True)


def event_outcomes(c: Canvas) -> None:
    steps = [
        ("Was it caused by our own bot?", "yes", "dropped_self_authored", "danger",
         "The agent never reacts to its own writes."),
        ("Does an enabled agent listen for it?", "no", "dropped_unbound", "danger",
         "Nobody asked for this event type."),
        ("Work key valid, and guard says yes?", "no", "skipped_guard", "danger",
         "The guard is a pure function. No model call."),
        ("Is a run already active for this item?", "yes", "coalesced", "ledger",
         "Joins the queued run, or waits for one follow-up."),
        ("Daily run cap of this item reached?", "yes", "capped", "ledger",
         "Default 10 a day. One catch-up run the next day."),
    ]  # fmt: skip
    tops = [234, 338, 492, 596, 700]
    c.box(48, 124, 400, 70, "Stored event", ["state received"], tone="trigger")
    c.text(590, 146, "Already sorted out before this point", size=16, weight=600, tone="muted")
    c.text(590, 170, "A bad signature gets 401 and leaves no row.", size=16, tone="muted")
    c.text(590, 193, "A redelivery finds its row and changes nothing.", size=16, tone="muted")
    c.group(
        28,
        428,
        1144,
        474,
        "For each listening agent. The event takes the strongest outcome.",
        anchor="end",
    )
    above = 194
    for i, (question, leave, outcome, tone, why) in enumerate(steps):
        y = tops[i]
        on = "ledger" if i > 1 else None
        c.edge((248, above), (248, y), pulse=True)
        if i:
            word = "no" if steps[i - 1][1] == "yes" else "yes"
            c.label(262, y - 12, word, anchor="start", on=on)
        c.box(48, y, 400, 70, question, tone="ledger", size=18)
        c.edge((448, y + 35), (590, y + 35), tone=tone)
        c.label(519, y + 40, leave, tone=tone, on=on)
        c.box(590, y, 562, 70, outcome, [why], tone=tone, align="start", mono=True, size=17)
        above = y + 70
    c.edge((248, above), (248, 814), pulse=True)
    c.label(262, 798, "no", anchor="start", on="ledger")
    c.box(
        48,
        814,
        1104,
        70,
        "dispatched",
        ["A new run is queued. It waits out the cooldown, 300 s by default from the last start."],
        tone="executor",
        mono=True,
        size=18,
    )


def run_states(c: Canvas) -> None:
    c.group(48, 124, 700, 470, "Active: at most one run per work item")
    c.group(812, 124, 340, 470, "Final")
    c.start(82, 290)
    c.edge((89, 290), (136, 290), pulse=True)
    c.box(136, 250, 190, 80, "queued", ["waiting for a slot"], tone="ledger", mono=True)
    c.box(
        136,
        450,
        190,
        80,
        "budget_blocked",
        ["waiting for money"],
        tone="ledger",
        mono=True,
        size=17,
        dashed=True,
    )
    c.box(530, 250, 180, 80, "running", ["lease and token"], tone="agent", mono=True)
    c.edge((326, 278), (530, 278), tone="agent", pulse=True)
    c.label(428, 268, "claimed, cost reserved", tone="agent", on="ledger")
    finals = [
        ("proposed", "a plan with actions", "executor"),
        ("completed_noop", "an empty plan", "executor"),
        ("failed", "error, or no attempts left", "danger"),
        ("failed_limit", "a limit was hit", "danger"),
    ]
    for i, (state, why, tone) in enumerate(finals):
        y = 176 + i * 104
        c.box(842, y, 280, 80, state, [why], tone=tone, mono=True)
        c.edge((710, 290), (780, 290), (780, y + 40), (842, y + 40), pulse=i == 0)
    c.edge((560, 250), (560, 196), (231, 196), (231, 250), dashed=True)
    c.label(396, 201, "lease lost or shutdown, attempts left", on="ledger")
    c.edge((190, 330), (190, 450))
    c.label(202, 394, "does not fit the cap", anchor="start", on="ledger")
    c.edge((326, 490), (620, 490), (620, 330))
    c.label(466, 480, "fits: money freed, or a new day", on="ledger")
    c.edge((231, 530), (231, 630), (982, 630), (982, 568), tone="danger")
    c.label(
        560,
        635,
        "worst case is above the whole daily cap (also straight from queued)",
        tone="danger",
    )
    c.text(48, 684, "Every claim raises the fencing token and counts one attempt (3 by default). "
           "Each change is written to run_state_history.", size=16, tone="muted")  # fmt: skip


def approval_execution(c: Canvas) -> None:
    c.group(48, 124, 408, 540, "Approval: one per plan", "human")
    c.start(72, 388)
    c.edge((79, 388), (102, 388), pulse=True)
    c.box(102, 350, 142, 76, "pending", ["72 h to decide"], tone="human", mono=True)
    outcomes = [
        ("approved", ["hash matches"], "executor", 200),
        ("rejected", ["hash matches"], "danger", 350),
        ("expired", ["deadline passed", "or newer plan"], "ledger", 500),
    ]
    for state, lines, tone, y in outcomes:
        c.box(294, y, 144, 88 if len(lines) == 2 else 76, state, lines, tone=tone, mono=True)
        target = y + (44 if len(lines) == 2 else 38)
        if target == 388:
            c.edge((244, 388), (294, 388))
        else:
            c.edge((244, 388), (268, 388), (268, target), (294, target), pulse=state == "approved")
    c.group(520, 124, 632, 540, "Execution: one per action, in plan order", "executor")
    c.edge((438, 238), (572, 238), tone="executor", pulse=True)
    c.label(488, 226, "creates", tone="executor")
    c.box(572, 200, 160, 76, "pending", ["next in line"], tone="ledger", mono=True)
    c.box(572, 400, 160, 76, "in_progress", ["lease and token"], tone="agent", mono=True, size=17)
    c.edge((612, 276), (612, 400), tone="agent", pulse=True)
    c.label(600, 344, "claim", tone="agent", anchor="end", on="executor")
    c.edge((692, 400), (692, 276), dashed=True)
    c.label(704, 344, "retry later", anchor="start", on="executor")
    finals = [
        ("succeeded", "the receipt says so", "executor", 170),
        ("reconciliation_required", "nobody knows if it happened", "human", 304),
        ("skipped_precondition", "world changed, or a step failed", "ledger", 412),
        ("failed", "refused, or 5 attempts used", "danger", 516),
    ]
    for state, why, tone, y in finals:
        c.box(850, y, 270, 80, state, [why], tone=tone, mono=True, size=16, line_size=15)
        c.edge((732, 438), (818, 438), (818, y + 40), (850, y + 40), pulse=state == "succeeded")
    c.edge((900, 304), (900, 250), tone="human")
    c.label(912, 282, "a person: it happened", tone="human", anchor="start", on="executor")
    c.edge(
        (1120, 344),
        (1136, 344),
        (1136, 632),
        (546, 632),
        (546, 256),
        (572, 256),
        tone="human",
        dashed=True,
    )
    c.label(800, 637, "a person: it did not happen, send again", tone="human", on="executor")
    c.text(48, 708, "If one action fails or is skipped, every later action of the plan becomes "
           "skipped_precondition, straight from pending.", size=16, tone="muted")  # fmt: skip


def crash_safe_send(c: Canvas) -> None:
    chain = [
        (48, "Attempt written", "in the ledger, before sending", "ledger"),
        (332, "Request sent", "to GitHub or another system", "executor"),
        (616, "Crash or timeout", "the answer never arrives", "danger"),
        (900, "Outcome unknown", "no receipt, or an ambiguous one", "ledger"),
    ]
    for i, (x, title, line, tone) in enumerate(chain):
        c.box(x, 124, 252, 84, title, [line], tone=tone, line_size=15, dashed=i == 3)
        if i < 3:
            c.edge((x + 252, 166), (x + 284, 166), tone=chain[i + 1][3], pulse=True)
    c.edge((1026, 208), (1026, 240), (600, 240), (600, 276), head="")
    c.edge((220, 304), (220, 276), (980, 276), (980, 304), head="arrow", tail="arrow")
    c.edge((600, 276), (600, 304))
    c.label(614, 263, "the effect class of the action decides", anchor="start")
    classes = [
        (48, "idempotent", ["Twice is the same as once.", "Example: add a label"], "executor"),
        (428, "reconcilable", ["It can look up what happened.", "Example: comment with a marker"],
         "agent"),
        (808, "unsafe (the default)", ["Neither of the two.", "Example: send an email"], "danger"),
    ]  # fmt: skip
    for x, name, lines, tone in classes:
        c.box(x, 304, 344, 100, name, lines, tone=tone, mono=True)
        c.edge((x + 172, 404), (x + 172, 444), tone=tone, pulse=True)
    c.box(48, 444, 344, 70, "Send again", ["same key, up to 5 attempts in total"], tone="executor")
    c.edge((220, 514), (220, 670), tone="executor")
    c.box(48, 670, 344, 70, "succeeded", ["the effect exists once"], tone="executor", mono=True)
    c.box(428, 444, 344, 70, "Look first", ["is the marker already there?"], tone="agent")
    c.edge((470, 514), (470, 600), (372, 600), (372, 670), tone="executor", pulse=True)
    c.label(470, 556, "there", tone="executor")
    c.edge((600, 514), (600, 670), tone="agent")
    c.label(600, 556, "not there", tone="agent")
    c.box(470, 670, 240, 70, "Send again", ["as a new attempt"], tone="agent")
    c.edge((730, 514), (730, 600), (860, 600), (860, 670), tone="human")
    c.label(748, 580, "unknown after 5 attempts", tone="human", anchor="start")
    c.box(808, 444, 344, 70, "Stop", ["never retried automatically"], tone="danger")
    c.edge((1040, 514), (1040, 670), tone="human")
    c.box(808, 670, 344, 70, "A person decides", ["reconciliation_required"], tone="human")


def lease_fencing(c: Canvas) -> None:
    x0, px = 190, 3.7  # x of second 0, pixels per second

    def at(second: float) -> float:
        return x0 + second * px

    for y, name, tone in ((174, "Worker A", "agent"), (334, "Ledger", "ledger"),
                          (494, "Worker B", "executor")):  # fmt: skip
        c.text(48, y + 6, name, size=18, weight=700, tone=tone)
        c.line((x0 - 20, y), (1152, y), dashed=True)
    c.bar(at(0), 150, 45 * px, 48, "agent", 0.45)
    c.text(at(22.5), 180, "works", size=16, weight=600, anchor="middle")
    c.bar(at(45), 150, 150 * px, 48, "danger", 0.12)
    c.text(
        at(120), 180, "frozen: laptop lid closed, VM moved", size=16, weight=600, anchor="middle"
    )
    c.bar(at(195), 150, 20 * px, 48, "danger", 0.45)
    c.text(at(205), 180, "wakes", size=16, weight=600, anchor="middle")
    c.bar(at(0), 310, 160 * px, 48, "agent", 0.25)
    c.text(at(80), 340, "lease of A, fencing token 1", size=16, weight=600, anchor="middle")
    c.bar(at(163), 310, 85 * px, 48, "executor", 0.25)
    c.text(at(205.5), 340, "lease of B, fencing token 2", size=16, weight=600, anchor="middle")
    c.bar(at(163), 470, 70 * px, 48, "executor", 0.45)
    c.text(at(198), 500, "does the work again", size=16, weight=600, anchor="middle")
    c.edge((at(1.5), 198), (at(1.5), 310), tone="agent", pulse=True)
    c.label(at(1.5) + 10, 260, "claim", anchor="start", tone="agent")
    for second in (20, 40):
        c.edge((at(second), 198), (at(second), 310), tone="agent", dashed=True, pulse=True)
    c.label(at(44), 260, "heartbeat: lease = now + 120 s", anchor="start", tone="agent")
    c.edge((at(165), 470), (at(165), 358), tone="executor", pulse=True)
    c.label(at(165) + 10, 420, "claim, token + 1", anchor="start", tone="executor")
    c.edge((at(205), 198), (at(205), 310), tone="danger", pulse=True)
    c.label(at(203) - 8, 240, "write with token 1", anchor="end", tone="danger")
    c.label(at(203) - 8, 266, "0 rows: refused, A stops", anchor="end", tone="danger")
    c.edge((at(231), 470), (at(231), 358), tone="executor", pulse=True)
    c.label(at(233) + 6, 404, "token 2:", anchor="start", tone="executor")
    c.label(at(233) + 6, 428, "1 row, saved", anchor="start", tone="executor")
    c.line((at(0), 548), (at(255), 548), tone="line")
    for second in range(0, 241, 40):
        c.line((at(second), 548), (at(second), 556), tone="line")
        c.text(at(second), 576, f"{second} s", size=15, tone="muted", anchor="middle")
    c.box(
        48,
        604,
        1104,
        60,
        "UPDATE runs SET ... WHERE id = :id AND fencing_token = :my_token",
        mono=True,
        size=17,
    )
    c.text(48, 696, "Several workers need PostgreSQL. With SQLite there is one worker, and the "
           "same check protects a run after a restart.", size=16, tone="muted")  # fmt: skip


def budget_protocol(c: Canvas) -> None:
    c.group(48, 124, 324, 536, "1  Reserve, once per attempt")
    c.group(412, 124, 376, 536, "2  Meter, for every request", "agent")
    c.group(828, 124, 324, 536, "3  Settle, when the run ends")
    c.box(68, 176, 284, 62, "Worker claims a run", tone="agent", size=17)
    c.edge((210, 238), (210, 274), pulse=True)
    c.box(
        68,
        274,
        284,
        96,
        "Does it fit today?",
        ["spent + reserved", "+ worst case <= daily cap"],
        size=17,
    )
    c.edge((130, 370), (130, 470), tone="danger")
    c.label(130, 424, "no", tone="danger", on="ledger")
    c.box(
        68,
        470,
        284,
        170,
        "No start",
        [
            "budget_blocked: waits for",
            "money or a new day",
            "failed_limit: larger than",
            "the whole daily cap",
        ],
        tone="danger",
        size=17,
    )
    c.edge((352, 322), (392, 322), (392, 196), (466, 196), pulse=True)
    c.label(392, 264, "yes")
    c.box(
        466,
        176,
        302,
        62,
        "Compute the worst case",
        ["input size, output ceiling, price"],
        tone="agent",
        size=17,
        line_size=15,
    )
    c.edge((617, 238), (617, 274), pulse=True)
    c.box(
        466,
        274,
        302,
        96,
        "Fits the reservation?",
        ["used + open requests + this one", "<= reserved amount"],
        size=17,
    )
    c.edge((536, 370), (536, 424), tone="agent", pulse=True)
    c.label(548, 403, "yes", anchor="start", tone="agent", on="agent")
    c.edge((698, 370), (698, 424), tone="danger")
    c.label(710, 403, "no", anchor="start", tone="danger", on="agent")
    c.box(466, 424, 144, 106, "Send", ["record before,", "real cost after"], tone="agent", size=17)
    c.box(624, 424, 144, 106, "Refused", ["never sent,", "failed_limit"], tone="danger", size=17)
    c.edge((466, 477), (438, 477), (438, 220), (466, 220), tone="agent", pulse=True)
    c.label(444, 454, "next", tone="agent", on="agent")
    c.edge((536, 530), (536, 578), tone="agent", pulse=True)
    c.edge((698, 530), (698, 578), tone="danger")
    c.box(466, 578, 302, 62, "Run ends", ["with a plan or with a reason"], size=17)
    c.edge((768, 609), (808, 609), (808, 207), (848, 207), pulse=True)
    c.box(
        848,
        176,
        284,
        62,
        "Book the cost",
        ["unknown cost counts as worst case"],
        size=17,
        line_size=15,
    )
    c.edge((990, 238), (990, 274), pulse=True)
    c.box(
        848,
        274,
        284,
        96,
        "Release the reservation",
        ["reserved goes down,", "spent goes up"],
        size=17,
    )
    c.box(
        848,
        470,
        284,
        170,
        "And after a crash?",
        [
            "The next worker settles",
            "the lost attempt",
            "with the same formula.",
            "No cost disappears.",
        ],
        dashed=True,
        size=17,
    )
    c.text(48, 702, "The check and the reservation are one conditional write, so workers cannot "
           "overshoot the cap together.", size=16, tone="muted")  # fmt: skip
    c.text(48, 728, "budget.breaker_enabled = false switches the daily cap off. The limit inside "
           "each run stays on.", size=16, tone="muted")  # fmt: skip


def ledger_erd(c: Canvas) -> None:
    col = (48, 334, 620, 906)
    row = (124, 326, 528, 730, 932)
    width = 246

    def table(x: float, y: float, name: str, fields: tuple[str, ...], tone: str) -> None:
        c.bar(x, y, width, 42 + len(fields) * 22, tone, 0.08, 10)
        c.bar(x, y, width, 30, tone, 0.28, 10)
        c.text(x + 12, y + 20, name, size=15, weight=700, mono=True)
        for i, field in enumerate(fields):
            c.text(x + 12, y + 50 + i * 22, field, size=15, mono=True, tone="muted")

    def link(*points: tuple[float, float], one: bool = False, null: bool = False) -> None:
        """From the referencing table to the referenced one. `one`: at most one row refers to it.
        `null`: the reference may be empty."""
        c.edge(*points, tail="opt" if one else "many", head="opt" if null else "one")

    table(
        col[0],
        row[0],
        "trigger_events",
        ("source, delivery_id  U", "event_type, actor", "payload", "state, outcome_reason"),
        "trigger",
    )
    table(
        col[1],
        row[0],
        "trigger_event_agents",
        ("event_id, agent_name  PK", "work_item_id, run_id", "outcome, reason"),
        "trigger",
    )
    table(
        col[2],
        row[0],
        "work_items",
        ("agent_name, work_key  U", "pending_version", "processed_version", "runs_day, runs_today"),
        "trigger",
    )
    table(
        col[3],
        row[0],
        "process_leases",
        ("name  PK", "owner, fencing_token", "expires_at"),
        "ledger",
    )
    table(col[1], row[1], "run_inputs", ("run_id, event_id  PK",), "ledger")
    table(
        col[2],
        row[1],
        "runs",
        (
            "work_item_id",
            "state, failure_reason",
            "worst_case_nanos",
            "fencing_token, lease_*",
            "contract_hash, trace_id",
        ),
        "agent",
    )
    table(col[3], row[1], "plans", ("run_id  U", "plan_hash", "content", "action_count"), "human")
    table(
        col[0],
        row[2],
        "run_state_history",
        ("run_id", "from_state, to_state", "actor, at"),
        "ledger",
    )
    table(col[1], row[2], "budget_days", ("day  PK", "spent_nanos", "reserved_nanos"), "agent")
    table(
        col[2],
        row[2],
        "budget_reservations",
        ("run_id, attempt_no  U", "day", "reserved_nanos", "state"),
        "agent",
    )
    table(
        col[3],
        row[2],
        "approvals",
        ("plan_id  U", "work_item_id", "state, expires_at", "decider"),
        "human",
    )
    table(col[0], row[3], "run_transcripts", ("run_id, attempt_no  PK", "messages"), "ledger")
    table(
        col[1],
        row[3],
        "spend_entries",
        ("call_record_id  U", "run_id, day", "basis, usd_nanos"),
        "agent",
    )
    table(
        col[2],
        row[3],
        "call_records",
        ("run_id, attempt_no", "reservation_id", "state, worst_case_nanos", "actual_nanos"),
        "agent",
    )
    table(
        col[3],
        row[3],
        "executions",
        (
            "approval_id, plan_id",
            "action_index",
            "idempotency_key  U",
            "effect_class, state",
            "fencing_token, lease_*",
        ),
        "executor",
    )
    table(
        col[2], row[4], "execution_receipts", ("attempt_id  U", "status, external_ref"), "executor"
    )
    table(
        col[3],
        row[4],
        "execution_attempts",
        ("execution_id,", "attempt_no  U", "kind: send, reconcile"),
        "executor",
    )

    link((334, 164), (294, 164))  # event agents -> events
    link((580, 164), (620, 164), null=True)  # event agents -> work items
    link((560, 232), (560, 292), (650, 292), (650, 326), null=True)  # event agents -> runs
    link((334, 352), (171, 352), (171, 254))  # inputs -> events
    link((580, 352), (620, 352))  # inputs -> runs
    link((743, 326), (743, 254))  # runs -> work items
    link((906, 370), (866, 370), one=True)  # plans -> runs
    link((1029, 528), (1029, 456), one=True)  # approvals -> plans
    link((906, 580), (890, 580), (890, 180), (866, 180))  # approvals -> work items
    link((1029, 730), (1029, 658))  # executions -> approvals
    link((1152, 770), (1174, 770), (1174, 370), (1152, 370))  # executions -> plans
    link((1029, 932), (1029, 882))  # attempts -> executions
    link((866, 966), (906, 966), one=True)  # receipts -> attempts
    link((760, 528), (760, 478))  # reservations -> runs
    link((620, 580), (580, 580))  # reservations -> days
    link((743, 730), (743, 658))  # call records -> reservations
    link((580, 770), (620, 770), one=True)  # spend -> call records
    link((420, 730), (420, 636))  # spend -> days
    link((620, 812), (606, 812), (606, 446), (620, 446))  # call records -> runs
    link((580, 806), (594, 806), (594, 420), (620, 420))  # spend -> runs
    link((294, 568), (308, 568), (308, 496), (644, 496), (644, 478))  # history -> runs
    link((294, 770), (320, 770), (320, 508), (664, 508), (664, 478))  # transcripts -> runs

    c.text(48, 404, "PK  primary key", size=15, tone="muted")
    c.text(48, 428, "U   unique", size=15, tone="muted")
    c.edge((48, 454), (98, 454), tail="many", head="one")
    c.text(106, 459, "many to 1", size=15, tone="muted")
    c.edge((190, 454), (236, 454), tail="opt", head="one")
    c.text(244, 459, "0..1 to 1", size=15, tone="muted")
    c.text(48, 930, "The constraints that carry the guarantees", size=17, weight=700)
    for i, line in enumerate((
        "source + delivery_id: an event is stored once",
        "one active run per work item: a partial unique index",
        "plan_id + action_index: one execution per action",
        "call_record_id: a request is booked once",
    )):  # fmt: skip
        c.text(48, 960 + i * 25, line, size=15, tone="muted")


def trust_boundaries(c: Canvas) -> None:
    c.group(48, 118, 1104, 158, "Outside", "danger")
    c.group(48, 372, 1104, 422, "")
    c.text(708, 404, "Your Nuvaryn processes", weight=600, tone="ledger", anchor="middle")
    outside = [
        (68, "Webhooks", "anyone can write text", "danger"),
        (284, "GitHub content", "anyone can write text", "danger"),
        (500, "Model provider", "sees every prompt", "ledger"),
        (716, "Reviewer", "trusted, can err", "human"),
        (932, "GitHub, changed", "labels, comments", "trigger"),
    ]
    for x, name, line, tone in outside:
        c.box(x, 162, 200, 94, name, [line], tone=tone, size=17)
    crossings = [
        (168, "danger", False, ["HMAC signature,", "size limit"]),
        (384, "danger", False, ["read token,", "read-only tools"]),
        (600, "agent", True, ["model key,", "metered"]),
        (816, "human", False, ["API token or shell,", "plan hash"]),
    ]
    for x, tone, both, controls in crossings:
        c.edge((x, 256), (x, 424), tone=tone, tail="arrow" if both else "", pulse=True)
        for i, line in enumerate(controls):
            c.label(x, 314 + i * 24, line, tone=tone)
    inside = [
        (68, 200, "Intake", "trigger", ["stores the event,", "runs nothing"], "webhook secret"),
        (
            284,
            416,
            "Agent and model layer",
            "agent",
            [
                "Text from outside sits in blocks with a random",
                "boundary. The output is a plan, never an act.",
            ],
            "read token, model key",
        ),
        (716, 200, "Approval", "human", ["one decision per", "plan, with deadline"], "API tokens"),
        (
            932,
            200,
            "Executor",
            "executor",
            ["approved actions", "only, checks first"],
            "write token",
        ),
    ]
    for x, w, name, tone, lines, holds in inside:
        c.box(x, 424, w, 110, name, lines, tone=tone, size=19)
        c.box(x, 542, w, 42, holds, tone=tone, size=15, dashed=True)
        c.edge((x + w / 2, 584), (x + w / 2, 660), tone=tone, tail="arrow")
    c.edge((1032, 424), (1032, 256), tone="executor", pulse=True)
    for i, line in enumerate(("write token, the", "only way to act")):
        c.label(1032, 314 + i * 24, line, tone="executor")
    c.label(168, 626, "event", tone="trigger", on="ledger")
    c.label(492, 626, "event in, plan out", tone="agent", on="ledger")
    c.label(816, 626, "plan, decision", tone="human", on="ledger")
    c.label(1032, 626, "action, receipt", tone="executor", on="ledger")
    c.store(
        68,
        660,
        1064,
        106,
        "Ledger",
        ["Holds payloads, prompts and plans, cleared after 30 days by default. Holds no secrets."],
    )
    c.text(48, 836, "Not covered", size=18, weight=700, tone="danger")
    c.text(190, 836, "Malicious project code or dependencies", size=16)
    c.text(552, 836, "A compromised host or database", size=16)
    c.text(850, 836, "Approvers who do not read the plan", size=16)
    c.text(48, 866, "Dashed: the secrets each part uses. Agent code gets settings without the "
           "write token, the model key and the webhook secret.", size=16, tone="muted")  # fmt: skip


def deployment(c: Canvas) -> None:
    c.box(48, 120, 1104, 58, "Internet, inbound: webhooks and reviewers", tone="trigger", size=17)
    c.group(48, 214, 500, 462, "One server with SQLite: start here")
    c.group(588, 214, 564, 462, "Several hosts with PostgreSQL")
    c.box(78, 262, 440, 58, "TLS reverse proxy", ["the only open port"], tone="trigger", size=17)
    c.edge((440, 178), (440, 262), tone="trigger", pulse=True)
    c.edge((140, 320), (140, 376), tone="trigger", pulse=True)
    c.label(152, 354, "127.0.0.1:8000", anchor="start", tone="trigger", on="ledger")
    for x, name in ((78, "serve"), (220, "scheduler"), (362, "worker")):
        c.box(x, 376, 126, 70, name, ["1 process"], mono=True, size=16, line_size=15,
              tone="agent" if name == "worker" else "ledger")  # fmt: skip
        c.edge((x + 63, 446), (x + 63, 496), pulse=True)
    c.store(78, 496, 410, 86, "ledger.db", ["a local disk, never a network share"])
    c.text(78, 622, "Exactly one worker. A second one refuses to start.", size=16, tone="muted")
    c.text(78, 648, "Back up this file: it is the whole state.", size=16, tone="muted")
    c.edge((488, 411), (518, 411), (518, 716), tone="agent", pulse=True)
    c.box(
        618,
        262,
        504,
        58,
        "Load balancer with TLS",
        ["health check on /readyz"],
        tone="trigger",
        size=17,
    )
    c.edge((870, 178), (870, 262), tone="trigger", pulse=True)
    for i, x in enumerate((618, 738)):
        c.box(x, 376, 106, 70, "serve", ["host " + "AB"[i]], mono=True, size=16, line_size=15)
        c.edge((x + 53, 320), (x + 53, 376), tone="trigger", pulse=i == 0)
        c.edge((x + 53, 446), (x + 53, 496), pulse=i == 0)
    c.box(858, 376, 112, 70, "scheduler", ["one is enough"], mono=True, size=16, line_size=15)
    c.edge((914, 446), (914, 496))
    for offset in (10, 5, 0):
        c.box(984 + offset, 376 - offset, 98, 70, "worker" if offset == 0 else "",
              ["1 to n"] if offset == 0 else [], tone="agent", mono=True, size=16,
              line_size=15)  # fmt: skip
    c.edge((1033, 446), (1033, 496), tone="agent", pulse=True)
    c.store(618, 496, 474, 86, "PostgreSQL", ["private network, claims skip locked rows"])
    c.text(618, 622, "Add workers on any host. Keep clocks in sync (NTP).", size=16, tone="muted")
    c.text(618, 648, "Back up this database: it is the whole state.", size=16, tone="muted")
    c.edge((1092, 411), (1122, 411), (1122, 716), tone="agent", pulse=True)
    c.box(
        48,
        716,
        1104,
        58,
        "Internet, outbound from workers only: model provider, GitHub API",
        tone="agent",
        size=17,
    )
    c.text(48, 812, "Same code and same guarantees on both sides: one contract test suite runs "
           "against both databases.", size=16, tone="muted")  # fmt: skip


DIAGRAMS = [
    Diagram("big-idea", "The AI proposes. A person decides.",
            "The AI prepares the work on its own. Nothing outside changes until someone says yes.",
            620, big_idea),
    Diagram("who-may-do-what", "Who may do what",
            "Three roles with separate powers, so no single one can cause damage alone.",
            580, who_may),
    Diagram("when-things-break", "When something goes wrong",
            "Five typical failures of unattended AI, and what Nuvaryn does about each.",
            670, when_things_break),
    Diagram("daily-budget", "A daily limit that holds",
            "Before a run starts, its highest possible cost is set aside. No room, no start.",
            660, daily_budget),
    Diagram("what-you-write", "What you write, what Nuvaryn does",
            "You bring an agent, a plan type and an executor. The contract connects them.",
            740, what_you_write),
    Diagram("system-context", "System context",
            "Who and what a Nuvaryn application talks to (C4 level 1).",
            900, system_context),
    Diagram("containers", "Processes and the ledger",
            "The processes never call each other. They only read and write rows (C4 level 2).",
            1010, containers),
    Diagram("modules", "Inside the package",
            "Package view: five contexts with pure rules, connected only through ports.",
            1070, modules),
    Diagram("one-event", "The path of one event",
            "A GitHub issue from webhook to comment, including the echo that is dropped.",
            1500, one_event),
    Diagram("event-outcomes", "What happens to an incoming event",
            "The dispatcher asks five questions in this order. Every event gets one outcome.",
            930, event_outcomes),
    Diagram("run-states", "Run lifecycle",
            "A run is one piece of thinking. It ends with a plan, without one, or with a reason.",
            720, run_states),
    Diagram("approval-execution", "Approval and execution lifecycle",
            "Approving a plan creates its executions in the same transaction.",
            740, approval_execution),
    Diagram("crash-safe-send", "A crash between sending and knowing",
            "Did the request arrive? The effect class of the action says what is safe to do next.",
            780, crash_safe_send),
    Diagram("lease-fencing", "Two workers, one run",
            "A worker that wakes up too late cannot overwrite the work of its successor.",
            730, lease_fencing),
    Diagram("budget-protocol", "How the budget cap is enforced",
            "Reserve before the run, meter before each request, settle at the end.",
            760, budget_protocol),
    Diagram("ledger-schema", "The ledger schema",
            "All 17 tables with their key columns and relations.",
            1070, ledger_erd),
    Diagram("trust-boundaries", "Trust boundaries",
            "Hostile text can reach the model. It cannot reach the token that writes.",
            900, trust_boundaries),
    Diagram("deployment", "Two ways to run it",
            "Start with one server and a file. Move to PostgreSQL when one worker is not enough.",
            846, deployment),
]  # fmt: skip


def svgs() -> dict[str, str]:
    """Every diagram in every theme, by file name."""
    out: dict[str, str] = {}
    for d in DIAGRAMS:
        for theme in THEMES:
            canvas = Canvas(theme, d.title, d.claim, d.height)
            d.draw(canvas)
            out[f"{d.slug}-{theme}.svg"] = canvas.render()
    return out


def main() -> None:
    target = DOCS / "assets" / "diagrams"
    target.mkdir(parents=True, exist_ok=True)
    for name, svg in svgs().items():
        (target / name).write_text(svg, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
