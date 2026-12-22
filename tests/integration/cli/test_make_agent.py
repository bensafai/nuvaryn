"""`nvrn make:agent NAME [--force]`."""

from __future__ import annotations

import importlib
import subprocess
import sys
from collections.abc import Generator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nuvaryn.agents.checks import check_contract
from nuvaryn.agents.contract import AgentContract
from nuvaryn.cli.main import app
from nuvaryn.governance.ports import PreconditionResult
from nuvaryn.settings import Settings

FILES = [
    "app/__init__.py",
    "app/agents/__init__.py",
    *(
        f"app/agents/support/{name}.py"
        for name in (
            "__init__",
            "agent",
            "contract",
            "schemas",
            "deps",
            "prompts",
            "capabilities",
            "executor",
        )
    ),
    "tests/agents/test_support.py",
]
SETTINGS = Settings.model_validate(
    {
        "budget": {"daily_cap_usd": "5"},
        "models": {
            "offline": True,
            "roles": {"default": {"chain": [{"provider": "openai", "model": "m"}]}},
        },
    }
)


@pytest.fixture
def root(tmp_path: Path) -> Generator[Path]:
    (tmp_path / "nuvaryn.toml").write_text('[budget]\ndaily_cap_usd = "5"\n', encoding="utf-8")
    sys.path.insert(0, str(tmp_path))
    try:
        yield tmp_path
    finally:
        sys.path.remove(str(tmp_path))
        for module in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
            del sys.modules[module]


def _make(root: Path, *args: str) -> tuple[int, str, str]:
    result = CliRunner().invoke(
        app,
        ["--settings", str(root / "nuvaryn.toml"), "make:agent", *args],
        env={"NUVARYN_PROFILE": "dev"},
    )
    return result.exit_code, result.stdout, result.stderr


def test_scaffolds_every_file(root: Path) -> None:
    code, out, err = _make(root, "support")

    assert code == 0, err
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*.py")) == sorted(FILES)
    assert all(f in out for f in FILES)


def test_scaffolded_contract_passes_every_registration_check(root: Path) -> None:
    _make(root, "support")

    contract = importlib.import_module("app.agents.support.contract").contract
    assert isinstance(contract, AgentContract)
    assert contract.name == "support"
    assert check_contract(contract, SETTINGS) == []


def test_scaffolded_prompt_reads_state_with_tools_and_wraps_events(root: Path) -> None:
    _make(root, "support")

    prompts = (root / "app/agents/support/prompts.py").read_text(encoding="utf-8")
    assert "format_events" in prompts
    assert "read-only tools" in prompts
    user_prompt = importlib.import_module("app.agents.support.prompts").user_prompt
    assert "UNTRUSTED" in user_prompt([_Event()])


def test_scaffolded_test_stubs_fail_offline(root: Path) -> None:
    _make(root, "support")

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/agents"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "failed" in result.stdout


def test_rerun_is_idempotent(root: Path) -> None:
    _make(root, "support")
    before = {p: p.read_bytes() for p in root.rglob("*.py")}

    code, out, _ = _make(root, "support")

    assert code == 0
    assert {p: p.read_bytes() for p in root.rglob("*.py")} == before
    assert "unchanged" in out


def test_modified_file_is_kept_without_force(root: Path) -> None:
    _make(root, "support")
    prompts = root / "app/agents/support/prompts.py"
    prompts.write_text("# mine\n", encoding="utf-8")

    code, _, err = _make(root, "support")
    assert code == 0
    assert prompts.read_text(encoding="utf-8") == "# mine\n"
    assert "app/agents/support/prompts.py" in err

    code, _, _ = _make(root, "support", "--force")
    assert code == 0
    assert "format_events" in prompts.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["Support", "1x", "a", "has-dash"])
def test_invalid_name_is_a_usage_error(root: Path, name: str) -> None:
    code, _, _ = _make(root, name)
    assert code == 2
    assert not (root / "app").exists()


class _Event:
    source = "manual"
    event_type = "manual"
    actor = None
    event_time = 0
    payload: dict[str, object] = {"key": "default", "data": {}}  # noqa: RUF012


def test_prints_the_settings_lines_that_enable_the_agent(root: Path) -> None:
    code, out, err = _make(root, "support")

    assert code == 0, err
    assert '[agents.support]\ncontract = "app.agents.support.contract:contract"' in out
    assert 'add "support" to enabled in the existing [agents] table' in out
    # a second [agents] header pasted below the generated one is a TOML error
    assert "\n[agents]\n" not in out


def test_a_name_that_collides_with_an_agent_module_is_refused(root: Path) -> None:
    module = root / "app" / "agents" / "hello.py"
    module.parent.mkdir(parents=True)
    module.write_text("contract = None\n", encoding="utf-8")

    code, _, err = _make(root, "hello")

    assert code == 2
    assert "app/agents/hello.py" in err
    assert not (root / "app" / "agents" / "hello").exists()


async def test_scaffolded_executor_follows_the_executor_interface(root: Path) -> None:
    _make(root, "support")
    module = importlib.import_module("app.agents.support.executor")

    check = await module.ExampleExecutor().check_preconditions({}, None)

    assert check == PreconditionResult(ok=True)
