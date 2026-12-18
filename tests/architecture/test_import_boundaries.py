"""Import-boundary rules: no pydantic-ai internals, domain packages stay pure.

Pure stdlib ``ast`` checks over ``src/nuvaryn``. Each rule is a function returning violations so
the rules themselves are tested against synthetic sources below.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "nuvaryn"
# Bounded contexts with a pure domain/ and a ports.py.
CONTEXTS = frozenset({"agents", "ingestion", "orchestration", "governance", "routing"})
# cronsim: a pure, dependency-free cron calculator, not infrastructure.
DOMAIN_ALLOWED_THIRD_PARTY = frozenset(
    {"pydantic", "pydantic_core", "typing_extensions", "cronsim"}
)


def _imported_modules(tree: ast.AST, module: str) -> list[tuple[int, str]]:
    """Absolute module names imported by ``tree``; relative imports resolved against ``module``."""
    found: list[tuple[int, str]] = []
    package = module.rsplit(".", 1)[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - (node.level - 1)]
                name = ".".join([*base, node.module] if node.module else base)
            else:
                name = node.module or ""
            found.append((node.lineno, name))
            # `from pkg import sub` may import a submodule: record pkg.sub too.
            found.extend((node.lineno, f"{name}.{alias.name}") for alias in node.names)
    return found


def _is_stdlib(name: str) -> bool:
    return name.split(".")[0] in sys.stdlib_module_names or name == "__future__"


def _context_of(module: str) -> str | None:
    parts = module.split(".")
    if len(parts) > 1 and parts[0] == "nuvaryn" and parts[1] in CONTEXTS:
        return parts[1]
    return None


def domain_violations(source: str, module: str) -> list[str]:
    """`<context>/domain/*` and `<context>/ports.py` import only stdlib, pydantic, own domain,
    and `nuvaryn.types`."""
    context = _context_of(module)
    own_domain = f"nuvaryn.{context}.domain"
    out: list[str] = []
    for line, name in _imported_modules(ast.parse(source), module):
        top = name.split(".")[0]
        if _is_stdlib(name) or top in DOMAIN_ALLOWED_THIRD_PARTY:
            continue
        if name == "nuvaryn.types" or name.startswith("nuvaryn.types."):
            continue
        if name == own_domain or name.startswith(own_domain + "."):
            continue
        out.append(f"{module}:{line} imports {name}")
    return out


def cross_context_violations(source: str, module: str) -> list[str]:
    """A context reaches another context only through its `ports` module."""
    context = _context_of(module)
    if context is None:
        return []
    out: list[str] = []
    for line, name in _imported_modules(ast.parse(source), module):
        other = _context_of(name)
        if other is None or other == context:
            continue
        rest = name.split(".")[2:]
        if rest[:1] == ["ports"] or not rest:
            # `from nuvaryn.x import ports` records both `nuvaryn.x` and `nuvaryn.x.ports`.
            continue
        out.append(f"{module}:{line} imports {name}")
    return out


def pydantic_ai_violations(source: str, module: str) -> list[str]:
    """No underscore-prefixed pydantic_ai names, no subclass or re-export of `Agent`."""
    tree = ast.parse(source)
    out: list[str] = []
    agent_aliases: set[str] = set()
    pai_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] != "pydantic_ai":
                    continue
                if any(p.startswith("_") for p in alias.name.split(".")):
                    out.append(f"{module}:{node.lineno} imports private {alias.name}")
                if alias.name == "pydantic_ai":
                    pai_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            if node.module.split(".")[0] != "pydantic_ai":
                continue
            if any(p.startswith("_") for p in node.module.split(".")):
                out.append(f"{module}:{node.lineno} imports private {node.module}")
            for alias in node.names:
                if alias.name.startswith("_"):
                    out.append(f"{module}:{node.lineno} imports private {alias.name}")
                if alias.name == "Agent":
                    agent_aliases.add(alias.asname or alias.name)
                    if alias.asname == "Agent":
                        out.append(f"{module}:{node.lineno} re-exports Agent")
        elif (
            isinstance(node, ast.Attribute)
            and node.attr.startswith("_")
            and isinstance(node.value, ast.Name)
            and node.value.id in pai_aliases
        ):
            out.append(f"{module}:{node.lineno} uses private pydantic_ai.{node.attr}")
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                target = base.value if isinstance(base, ast.Subscript) else base
                is_agent = (isinstance(target, ast.Name) and target.id in agent_aliases) or (
                    isinstance(target, ast.Attribute)
                    and target.attr == "Agent"
                    and isinstance(target.value, ast.Name)
                    and target.value.id in pai_aliases
                )
                if is_agent:
                    out.append(f"{module}:{node.lineno} subclasses pydantic_ai.Agent")
        elif isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "__all__" in names and isinstance(node.value, ast.List | ast.Tuple):
                exported = {e.value for e in node.value.elts if isinstance(e, ast.Constant)}
                if exported & agent_aliases:
                    out.append(f"{module}:{node.lineno} re-exports Agent via __all__")
    return out


def _is_executor_module(name: str) -> bool:
    parts = name.split(".")
    return parts[:2] == ["nuvaryn", "adapters"] and parts[3:4] == ["executors"]


def write_client_violations(source: str, module: str) -> list[str]:
    """Write clients (`adapters/*/executors`) are imported only from other executor modules.

    Executors are loaded by dotted path from settings, so nothing else needs a static import
    (the LLM-reachable side never holds a write client)."""
    if _is_executor_module(module):
        return []
    return [
        f"{module}:{line} imports write client {name}"
        for line, name in _imported_modules(ast.parse(source), module)
        if _is_executor_module(name)
    ]


def _modules() -> list[tuple[str, Path]]:
    result: list[tuple[str, Path]] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC.parent).with_suffix("")
        result.append((".".join(rel.parts), path))
    return result


def _is_domain_or_port(module: str) -> bool:
    parts = module.split(".")
    return _context_of(module) is not None and (
        (len(parts) > 2 and parts[2] == "domain") or parts[2:] == ["ports"]
    )


def test_domain_and_ports_import_only_stdlib_pydantic_and_own_domain() -> None:
    violations = [
        v
        for module, path in _modules()
        if _is_domain_or_port(module)
        for v in domain_violations(path.read_text(encoding="utf-8"), module)
    ]
    assert violations == []


def test_contexts_reach_each_other_only_through_ports() -> None:
    violations = [
        v
        for module, path in _modules()
        for v in cross_context_violations(path.read_text(encoding="utf-8"), module)
    ]
    assert violations == []


def test_no_private_pydantic_ai_and_no_agent_subclass_or_reexport() -> None:
    violations = [
        v
        for module, path in _modules()
        for v in pydantic_ai_violations(path.read_text(encoding="utf-8"), module)
    ]
    assert violations == []


# --- self-tests: each rule must catch a known-bad source --------------------------------------


@pytest.mark.parametrize(
    ("source", "bad"),
    [
        ("import json\nfrom pydantic import BaseModel\nfrom nuvaryn.types import Nanos", False),
        ("from . import run_states\nfrom .budget import x", False),
        ("import sqlalchemy", True),
        ("from nuvaryn.adapters.ledger import repo", True),
        ("from nuvaryn.governance.domain import approval", True),
        ("from ..ports import Clock", True),
    ],
)
def test_domain_rule_self_check(source: str, bad: bool) -> None:
    assert bool(domain_violations(source, "nuvaryn.orchestration.domain.work_item")) is bad


@pytest.mark.parametrize(
    ("source", "bad"),
    [
        ("from nuvaryn.orchestration.ports import Clock", False),
        ("from nuvaryn.orchestration import ports", False),
        ("from nuvaryn.governance.domain import approval", False),
        ("from nuvaryn.adapters.ledger import repo", False),
        ("from nuvaryn.orchestration.domain.budget import x", True),
        ("from nuvaryn.orchestration import run_loop", True),
        ("import nuvaryn.routing.metering", True),
    ],
)
def test_cross_context_rule_self_check(source: str, bad: bool) -> None:
    assert bool(cross_context_violations(source, "nuvaryn.governance.service")) is bad


@pytest.mark.parametrize(
    ("source", "bad"),
    [
        ("from pydantic_ai import Agent\nagent = Agent('test')", False),
        ("from pydantic_ai.models.wrapper import WrapperModel", False),
        ("from pydantic_ai._utils import now_utc", True),
        ("from pydantic_ai import _utils", True),
        ("import pydantic_ai._run_context", True),
        ("import pydantic_ai\nx = pydantic_ai._utils", True),
        ("from pydantic_ai import Agent\nclass A(Agent): ...", True),
        ("from pydantic_ai import Agent\nclass A(Agent[int, str]): ...", True),
        ("import pydantic_ai\nclass A(pydantic_ai.Agent): ...", True),
        ("from pydantic_ai import Agent as Agent", True),
        ("from pydantic_ai import Agent\n__all__ = ['Agent']", True),
    ],
)
def test_pydantic_ai_rule_self_check(source: str, bad: bool) -> None:
    assert bool(pydantic_ai_violations(source, "nuvaryn.agents.registry")) is bad


def test_write_clients_are_imported_only_from_executor_modules() -> None:
    violations = [
        v
        for module, path in _modules()
        for v in write_client_violations(path.read_text(encoding="utf-8"), module)
    ]
    assert violations == []


@pytest.mark.parametrize(
    ("source", "module", "bad"),
    [
        ("from nuvaryn.adapters.github.read_client import read_clients", "nuvaryn.agents.x", False),
        ("from nuvaryn.adapters.github.http import github_client", "nuvaryn.agents.x", False),
        ("from nuvaryn.adapters.github.executors import X", "nuvaryn.adapters.x.executors", False),
        ("from nuvaryn.adapters.github.executors import X", "nuvaryn.agents.roles", True),
        ("from nuvaryn.adapters.github import executors", "nuvaryn.cli.main", True),
        ("import nuvaryn.adapters.github.executors", "nuvaryn.adapters.github.read_client", True),
        ("from .executors import X", "nuvaryn.adapters.github.read_client", True),
    ],
)
def test_write_client_rule_self_check(source: str, module: str, bad: bool) -> None:
    assert bool(write_client_violations(source, module)) is bad
