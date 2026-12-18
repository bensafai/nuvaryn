"""Settings sources with per-value provenance.

Each source is read into a nested dict of leaves. Leaves are merged in precedence order and the
winning source of every leaf is kept. Only files are read, project code is never imported.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ENV_PREFIX = "NUVARYN_"
DELIMITER = "__"
SETTINGS_FILE = "nuvaryn.toml"


@dataclass(frozen=True, slots=True)
class Provenance:
    layer: str
    file: str | None = None
    line: int | None = None

    def describe(self) -> str:
        if self.layer == "env":
            return f"env {self.file}"
        if self.file is None:
            return self.layer
        return f"{self.layer} {self.file}" + (f":{self.line}" if self.line else "")


type Leaves = dict[str, tuple[Any, Provenance]]

_HEADER = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(?:#.*)?$")
_KEY = re.compile(r"^\s*([A-Za-z0-9_\-.\"' ]+?)\s*=")


_SEGMENT = re.compile(r"\s*(\"[^\"]*\"|'[^']*'|[^.]+)\s*")


def split_path(path: str) -> list[str]:
    """Segments of a dotted path. A quoted segment keeps its dots, e.g. `"github.com"`."""
    return [m.group(1).strip().strip("\"'") for m in _SEGMENT.finditer(path)]


def join_path(parts: Iterable[str]) -> str:
    return ".".join(f'"{p}"' if "." in p else p for p in parts)


def toml_lines(text: str) -> dict[str, int]:
    """Line number of every `key =` assignment by dotted path.

    shortcut: a line scanner, not a TOML parser. Keys inside multi-line strings could be misread,
    upgrade to a span-aware parser if provenance ever points to the wrong line.
    """
    lines: dict[str, int] = {}
    table: list[str] = []
    for no, line in enumerate(text.splitlines(), start=1):
        if header := _HEADER.match(line):
            table = split_path(header.group(1))
            lines.setdefault(join_path(table), no)
        elif key := _KEY.match(line):
            lines[join_path([*table, *split_path(key.group(1))])] = no
    return lines


def flatten(data: Mapping[str, Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
    """Leaves by dotted path. Non-empty tables recurse, everything else is a leaf."""
    for key, value in data.items():
        path = f"{prefix}{join_path([key])}"
        if isinstance(value, Mapping) and value:
            yield from flatten(value, f"{path}.")  # pyright: ignore[reportUnknownArgumentType]
        else:
            yield path, value


def unflatten(leaves: Mapping[str, Any]) -> dict[str, Any]:
    root: dict[str, Any] = {}
    for path, value in leaves.items():
        node = root
        *parents, last = split_path(path)
        for part in parents:
            node = node.setdefault(part, {})
        node[last] = value
    return root


def _line_of(lines: Mapping[str, int], path: str) -> int | None:
    # A leaf inside an inline table has no own line: fall back to its nearest parent key.
    parts = split_path(path)
    while parts:
        if (line := lines.get(join_path(parts))) is not None:
            return line
        parts.pop()
    return None


def read_toml(path: Path) -> tuple[Leaves, dict[str, Leaves]]:
    """Base leaves and every profile's leaves of the settings file, by profile name."""
    if not path.is_file():
        return {}, {}
    text = path.read_text(encoding="utf-8")
    data = tomllib.loads(text)
    lines = toml_lines(text)
    profiles = data.pop("profile", {})
    file = str(path)
    base = {k: (v, Provenance("toml", file, _line_of(lines, k))) for k, v in flatten(data)}
    overlays = {
        name: {
            k: (v, Provenance(f"profile:{name}", file, _line_of(lines, f"profile.{name}.{k}")))
            for k, v in flatten(table)
        }
        for name, table in profiles.items()
    }
    return base, overlays


def _coerce(value: str) -> Any:
    # Complex values in env vars and secret files are JSON, like pydantic-settings does.
    if value[:1] in "[{":
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def env_path(name: str, top_level: frozenset[str]) -> str | None:
    """`NUVARYN_WORKER__RUN_SLOTS` → `worker.run_slots`. None for names outside the tree."""
    if not name.startswith(ENV_PREFIX):
        return None
    parts = name.removeprefix(ENV_PREFIX).lower().split(DELIMITER)
    return join_path(parts) if parts[0] in top_level else None


def read_env(env: Mapping[str, str], top_level: frozenset[str]) -> Leaves:
    return {
        path: (_coerce(value), Provenance("env", name))
        for name, value in env.items()
        if (path := env_path(name, top_level)) is not None
    }


def read_dotenv(path: Path, top_level: frozenset[str]) -> Leaves:
    if not path.is_file():
        return {}
    leaves: Leaves = {}
    for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        name, sep, value = line.partition("=")
        name = name.strip().removeprefix("export ").strip()
        if not sep or name.startswith("#"):
            continue
        if (p := env_path(name, top_level)) is not None:
            leaves[p] = (_coerce(value.strip().strip("\"'")), Provenance("dotenv", str(path), no))
    return leaves


def read_secret_files(directory: Path, top_level: frozenset[str]) -> Leaves:
    """One file per secret, named like its environment variable (REVIEW item 9)."""
    if not directory.is_dir():
        return {}
    return {
        p: (_coerce(f.read_text(encoding="utf-8").strip()), Provenance("secret_file", str(f)))
        for f in sorted(directory.iterdir())
        if f.is_file() and (p := env_path(f.name, top_level)) is not None
    }


def read_cli(cli: Mapping[str, Any]) -> Leaves:
    return {key: (value, Provenance("cli")) for key, value in cli.items()}


def merge(*layers: Leaves) -> Leaves:
    """Later layers win. A leaf replaces every leaf below or above it in the tree."""
    merged: Leaves = {}
    for layer in layers:
        for path, item in layer.items():
            for existing in [
                k for k in merged if k.startswith(f"{path}.") or path.startswith(f"{k}.")
            ]:
                del merged[existing]
            merged[path] = item
    return merged
