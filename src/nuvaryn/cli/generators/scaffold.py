"""Idempotent template rendering for `nvrn init` and `nvrn make:*`.

A target that already holds the rendered text is unchanged. One that differs is user-modified and
kept unless `force` is set.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from string import Template

SUFFIX = ".tmpl"
DOT = re.compile(r"(^|/)dot\.")


@dataclass
class ScaffoldResult:
    created: list[str] = field(default_factory=list[str])
    unchanged: list[str] = field(default_factory=list[str])
    kept: list[str] = field(default_factory=list[str])  # user-modified, not overwritten
    overwritten: list[str] = field(default_factory=list[str])


def _templates(directory: Traversable, prefix: str = "") -> list[tuple[str, Traversable]]:
    found: list[tuple[str, Traversable]] = []
    for entry in directory.iterdir():
        if entry.is_dir():
            found += _templates(entry, f"{prefix}{entry.name}/")
        elif entry.name.endswith(SUFFIX):
            found.append((f"{prefix}{entry.name.removesuffix(SUFFIX)}", entry))
    return sorted(found, key=lambda item: item[0])


def render(template: str, values: dict[str, str]) -> dict[str, str]:
    """Relative path -> text of every file of templates/<template>.

    `__name__` in a path becomes values["name"]. A path segment starting with `dot.` becomes a
    dotfile: dotfiles may not survive packaging.
    """
    directory = files("nuvaryn.cli.generators").joinpath("templates", template)
    return {
        DOT.sub(r"\1.", relative.replace("__name__", values["name"])): Template(
            source.read_text(encoding="utf-8")
        ).substitute(values)
        for relative, source in _templates(directory)
    }


def scaffold(template: str, root: Path, values: dict[str, str], *, force: bool) -> ScaffoldResult:
    """Render templates/<template> into root."""
    result = ScaffoldResult()
    for relative, text in render(template, values).items():
        target = root / relative
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            result.created.append(relative)
        elif target.read_text(encoding="utf-8") == text:
            result.unchanged.append(relative)
            continue
        elif not force:
            result.kept.append(relative)
            continue
        else:
            result.overwritten.append(relative)
        target.write_text(text, encoding="utf-8")
    return result
