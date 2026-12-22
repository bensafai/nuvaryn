"""Every code example in docs/ and README.md executes.

- `python` blocks run. A block whose first line is `# app/agents/<name>.py` is written into a fresh
  `nvrn init` project, whose offline suite must then pass (`agents:check` would need the provider
  extra, which framework CI does not install).
- `toml` blocks parse.
- `bash` blocks: every `nvrn` command line parses against the real CLI (commands, arguments,
  options), without running. Other lines are left to the quickstart scenarios.
- `text` blocks are output, placeholders or pseudo code and are not run.
- The generated references and diagrams match the code, every diagram shown exists, and
  the hello world has at most 40 lines.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import typer.main

from nuvaryn.cli.main import app

CODE = Path(__file__).resolve().parents[2]
README = CODE / "README.md"
FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.MULTILINE | re.DOTALL)
LOCAL_IMAGE = re.compile(r'(?:src|srcset)="(?!https?:)([^"]+)"')
NVRN = re.compile(r"^(?:uv run |uvx --from (?:\./)?nuvaryn )?nvrn (.+)$")


def _sources() -> list[Path]:
    found = sorted((CODE / "docs").rglob("*.md"))
    return [*found, README]


def _blocks(language: str) -> list[Any]:
    params: list[Any] = []
    for path in _sources():
        for n, match in enumerate(FENCE.finditer(path.read_text(encoding="utf-8"))):
            if match.group(1) == language:
                label = f"{path.relative_to(CODE)}#{n}"
                params.append(pytest.param(match.group(2), id=label))
    return params


def _project_file(code: str) -> str | None:
    first = code.splitlines()[0]
    match = re.fullmatch(r"# (app/agents/\w+\.py)", first)
    return match.group(1) if match else None


def _no_lock(root: Path) -> None:
    return None


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from typer.testing import CliRunner

    base = tmp_path_factory.mktemp("docs")
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(base)
        mp.setattr("nuvaryn.cli.commands.init.lock", _no_lock)
        result = CliRunner().invoke(app, ["init", "hello", "--no-input"])
    assert result.exit_code == 0, result.output
    return base / "hello"


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("NUVARYN_")}
    return subprocess.run(  # noqa: S603 fixed interpreter and arguments
        [sys.executable, *args], cwd=cwd, env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize("code", _blocks("python"))
def test_python_example_runs(code: str, project: Path) -> None:
    target = _project_file(code)
    if target is None:
        exec(compile(code, "<doc example>", "exec"), {"__name__": "doc_example"})  # noqa: S102
        return
    (project / target).write_text(code, encoding="utf-8")
    suite = _run(["-m", "pytest", "-q", "-p", "no:cacheprovider"], project)
    assert suite.returncode == 0, suite.stdout + suite.stderr


@pytest.mark.parametrize("code", _blocks("toml"))
def test_toml_example_parses(code: str) -> None:
    tomllib.loads(code)


def _split_global_options(root: Any, args: list[str]) -> list[str]:
    """Drop the global options in front of the command name, as the CLI parser would."""
    options = {name: p for p in root.params for name in p.opts}
    while args and args[0] in options:
        args = args[1:] if options[args[0]].is_flag else args[2:]
    return args


@pytest.mark.parametrize("code", _blocks("bash"))
def test_nvrn_commands_parse(code: str) -> None:
    root: Any = typer.main.get_command(app)
    for line in code.splitlines():
        match = NVRN.match(line.strip())
        if match is None:
            continue
        name, *rest = _split_global_options(root, shlex.split(match.group(1)))
        command = root.get_command(None, name)
        assert command is not None, f"no command {name!r}"
        while hasattr(command, "get_command"):  # command groups such as `approvals`
            name, *rest = rest
            command = command.get_command(None, name)
            assert command is not None, f"no command {name!r}"
        command.make_context(name, rest)  # raises on unknown options or missing arguments


def test_hello_world_has_at_most_40_lines() -> None:
    hello = [
        code
        for path in _sources()
        for language, code in FENCE.findall(path.read_text(encoding="utf-8"))
        if language == "python" and code.startswith("# app/agents/hello.py")
    ]

    assert hello, "no hello-world example found"
    assert all(len(code.splitlines()) - 1 <= 40 for code in hello)  # minus the path line


def test_generated_diagrams_are_current(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "path", [str(CODE / "scripts"), *sys.path])
    expected = importlib.import_module("gen_diagrams").svgs()
    folder = CODE / "docs/assets/diagrams"
    committed = {p.name: p.read_text(encoding="utf-8") for p in folder.glob("*.svg")}

    assert committed == expected, "run: uv run python scripts/gen_diagrams.py"


def test_pages_show_every_diagram_and_no_missing_image() -> None:
    shown: set[Path] = set()
    for page in _sources():
        for target in LOCAL_IMAGE.findall(page.read_text(encoding="utf-8")):
            image = (page.parent / target).resolve()
            assert image.is_file(), f"{page.relative_to(CODE)} shows missing {target}"
            shown.add(image)

    assert set((CODE / "docs/assets/diagrams").glob("*.svg")) <= shown


def test_generated_references_are_current() -> None:
    spec = importlib.util.spec_from_file_location(
        "gen_reference", CODE / "scripts/gen_reference.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    hint = "run: uv run python scripts/gen_reference.py"

    assert (CODE / "docs/reference/settings.md").read_text(
        encoding="utf-8"
    ) == module.settings_md(), hint
    assert (CODE / "docs/reference/cli.md").read_text(encoding="utf-8") == module.cli_md(), hint
