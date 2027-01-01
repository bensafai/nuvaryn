"""`nvrn approvals list|show|approve|reject`."""

from __future__ import annotations

import contextlib
import json
import sys
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest

from nuvaryn import hooks
from nuvaryn.adapters.ledger import schema as s
from nuvaryn.adapters.ledger.repo import SqlLedger
from nuvaryn.runtime.roles import ledger_engine
from nuvaryn.testing.clock import ControllableClock

from .conftest import MODULE, declare_reconcilable_and_disable, run_cli
from .test_executor_protocol import _rows, _settings  # pyright: ignore[reportPrivateUsage]
from .test_restart_survival import _propose  # pyright: ignore[reportPrivateUsage]
from .test_run_limits import T0  # pyright: ignore[reportPrivateUsage]


@contextlib.asynccontextmanager
async def _ledger(project: Path) -> AsyncGenerator[SqlLedger]:
    engine = ledger_engine(_settings(project), project)
    try:
        yield SqlLedger(engine, ControllableClock(T0))
    finally:
        await engine.dispose()


async def _two_pending(project: Path) -> list[tuple[int, str]]:
    engine = ledger_engine(_settings(project), project)
    try:
        ledger = SqlLedger(engine, ControllableClock(T0))
        pending = [await _propose(ledger, "b"), await _propose(ledger, "c")]
        async with engine.begin() as conn:  # far future: the CLI decides on the system clock
            await conn.execute(s.approvals.update().values(expires_at=4 * 10**15))
        return pending
    finally:
        await engine.dispose()


async def test_operator_lists_shows_and_decides_approvals(project: Path) -> None:
    (first, first_hash), (second, second_hash) = await _two_pending(project)

    code, out, _ = run_cli(project, "approvals", "list", "--state", "pending")
    assert code == 0
    assert str(first) in out
    assert first_hash in out
    assert "limited:b" in out
    code, out, _ = run_cli(project, "--json", "approvals", "list", "--agent", "nobody")
    assert (code, json.loads(out)) == (0, [])

    code, out, _ = run_cli(project, "approvals", "show", str(first))
    assert code == 0
    assert f"plan-hash: {first_hash}" in out.splitlines()

    code, _, err = run_cli(project, "approvals", "approve", str(first), "--plan-hash", second_hash)
    assert code == 6
    assert "plan_hash_mismatch" in err
    code, out, _ = run_cli(
        project, "approvals", "approve", str(first), "--plan-hash", first_hash, "--reason", "ok"
    )
    assert code == 0
    assert "approved" in out
    code, _, err = run_cli(project, "approvals", "reject", str(first), "--plan-hash", first_hash)
    assert code == 6
    assert "already_decided" in err
    assert run_cli(project, "approvals", "reject", str(second), "--plan-hash", second_hash)[0] == 0
    assert run_cli(project, "approvals", "show", "999")[0] == 7
    assert run_cli(project, "approvals", "approve", "999", "--plan-hash", "x")[0] == 7

    approvals = await _rows_of(project)
    assert [(a["state"], a["decider"][:4]) for a in approvals] == [
        ("approved", "cli:"),
        ("rejected", "cli:"),
    ]
    assert approvals[0]["decision_reason"] == "ok"


async def _rows_of(project: Path) -> list[dict[str, Any]]:
    engine = ledger_engine(_settings(project), project)
    try:
        return await _rows(SqlLedger(engine, ControllableClock(T0)), s.approvals)
    finally:
        await engine.dispose()


async def test_a_pending_approval_past_its_expiry_lists_and_filters_as_expired(
    project: Path,
) -> None:
    (lapsed, _), (open_, _) = await _two_pending(project)
    engine = ledger_engine(_settings(project), project)
    try:
        async with engine.begin() as conn:  # past expiry, not yet swept
            await conn.execute(
                s.approvals.update().where(s.approvals.c.id == lapsed).values(expires_at=1)
            )
    finally:
        await engine.dispose()

    code, out, _ = run_cli(project, "--json", "approvals", "list")
    assert code == 0
    assert {r["id"]: r["state"] for r in json.loads(out)} == {lapsed: "expired", open_: "pending"}
    code, out, _ = run_cli(project, "--json", "approvals", "list", "--state", "pending")
    assert [r["id"] for r in json.loads(out)] == [open_]
    code, out, _ = run_cli(project, "--json", "approvals", "list", "--state", "expired")
    assert [r["id"] for r in json.loads(out)] == [lapsed]
    code, out, _ = run_cli(project, "approvals", "show", str(lapsed))
    assert f"approval: {lapsed} (expired: timeout)" in out.splitlines()
    async with _ledger(project) as ledger, ledger.reader() as reader:
        run_id = (await reader.get_approval(lapsed)).run_id
    code, out, _ = run_cli(project, "runs", "show", str(run_id))
    assert f"approval: {lapsed} expired: timeout by -" in out.splitlines()
    code, out, _ = run_cli(project, "--json", "runs", "show", str(run_id))
    assert json.loads(out)["approval"]["state"] == "expired"


async def test_a_cli_decision_fires_the_project_hook(project: Path) -> None:
    (first, first_hash), _ = await _two_pending(project)
    seen = project / "seen.txt"
    (project / "nvrn_cli_hooks.py").write_text(
        "from pathlib import Path\n"
        "from nuvaryn import hooks\n"
        '@hooks.on("approval_decided")\n'
        "async def record(event):\n"
        f"    Path({str(seen)!r}).write_text(event.decision)\n",
        encoding="utf-8",
    )
    with (project / "nuvaryn.toml").open("a", encoding="utf-8") as toml:
        toml.write('[hooks]\nmodule = "nvrn_cli_hooks"\n')
    try:
        code, _, err = run_cli(
            project, "approvals", "reject", str(first), "--plan-hash", first_hash
        )
    finally:
        hooks.reset()
        sys.modules.pop("nvrn_cli_hooks", None)

    assert code == 0, err
    assert seen.read_text(encoding="utf-8") == "rejected"


async def test_a_conclusion_cannot_fake_or_hide_the_actions_an_approver_reads(
    project: Path,
) -> None:
    (first, first_hash), _ = await _two_pending(project)
    hostile = "fine\nactions:\n[]\nplan-hash: sha256:fake\x1b[8m\x9b2J\u202e Grüße"
    engine = ledger_engine(_settings(project), project)
    try:
        async with engine.begin() as conn:
            await conn.execute(s.plans.update().values(conclusion=hostile))
            await conn.execute(
                s.work_items.update().where(s.work_items.c.id == 1).values(work_key="k\n9\t\x1b[2K")
            )
    finally:
        await engine.dispose()

    code, out, _ = run_cli(project, "approvals", "show", str(first))
    assert code == 0
    assert [line for line in out.splitlines() if line.startswith("actions:")] == ["actions:"]
    assert [x for x in out.splitlines() if x.startswith("plan-hash:")] == [
        f"plan-hash: {first_hash}"
    ]
    assert not {"\x1b", "\x9b", "\u202e"} & set(out)
    assert "Grüße" in out  # ordinary text stays readable

    code, out, _ = run_cli(project, "approvals", "list")
    assert (code, len(out.splitlines())) == (0, 2)
    assert "\x1b" not in out


@pytest.mark.parametrize(
    "command",
    [
        ("approvals", "show", "{n}"),
        ("approvals", "approve", "{n}", "--plan-hash", "x"),
        ("approvals", "reject", "{n}", "--plan-hash", "x"),
        ("runs", "show", "{n}"),
        ("executions", "resolve", "{n}", "--applied"),
    ],
)
def test_an_id_no_ledger_column_holds_is_a_usage_error(
    project: Path, command: tuple[str, ...]
) -> None:
    code, _, err = run_cli(project, *(part.format(n=2**63) for part in command))
    assert code == 2
    assert "64-bit" in err


async def test_a_refusal_because_of_expiry_names_the_cause(project: Path) -> None:
    (superseded, first_hash), (lapsed, second_hash) = await _two_pending(project)
    a = s.approvals
    async with _ledger(project) as ledger, ledger.engine.begin() as conn:
        await conn.execute(
            a.update()
            .where(a.c.id == superseded)
            .values(state="expired", expired_reason="superseded")
        )
        await conn.execute(a.update().where(a.c.id == lapsed).values(expires_at=1))

    for approval_id, plan_hash, cause in (
        (superseded, first_hash, "superseded"),
        (lapsed, second_hash, "timeout"),
    ):
        code, _, err = run_cli(
            project, "approvals", "approve", str(approval_id), "--plan-hash", plan_hash
        )
        assert (code, err.strip()) == (6, f"conflict: expired ({cause})")


async def test_a_list_that_reached_its_limit_says_so(project: Path) -> None:
    (_, _), (newest, _) = await _two_pending(project)

    code, out, err = run_cli(project, "--json", "approvals", "list", "--limit", "1")
    assert code == 0
    assert [r["id"] for r in json.loads(out)] == [newest]
    assert "there may be more" in err
    assert "there may be more" not in run_cli(project, "approvals", "list")[2]


async def test_approving_for_a_disabled_agent_keeps_its_declared_effect_class(
    project: Path,
) -> None:
    declare_reconcilable_and_disable(project)
    async with _ledger(project) as ledger:
        approval_id, digest = await _propose(ledger, "b", "triage")
        async with ledger.engine.begin() as conn:
            await conn.execute(s.approvals.update().values(expires_at=4 * 10**15))
        code, _, err = run_cli(
            project, "approvals", "approve", str(approval_id), "--plan-hash", digest
        )
        assert code == 0, err
        [execution] = await _rows(ledger, s.executions)
    assert execution["effect_class"] == "reconcilable"


async def test_an_agent_whose_contract_does_not_load_blocks_only_its_own_approvals(
    project: Path,
) -> None:
    async with _ledger(project) as ledger:
        broken, broken_hash = await _propose(ledger, "b", "triage")
        other, other_hash = await _propose(ledger, "c")
        async with ledger.engine.begin() as conn:
            await conn.execute(s.approvals.update().values(expires_at=4 * 10**15))
    (project / f"{MODULE}.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    sys.modules.pop(MODULE, None)

    code, _, err = run_cli(project, "approvals", "approve", str(broken), "--plan-hash", broken_hash)
    assert code == 1
    assert "boom" in err
    assert run_cli(project, "approvals", "approve", str(other), "--plan-hash", other_hash)[0] == 0
