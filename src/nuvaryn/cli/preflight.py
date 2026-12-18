"""Python version and extras check before any command runs."""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from importlib.util import find_spec
from pathlib import Path

from nuvaryn.settings import Settings

MIN_PYTHON = (3, 12)
# Provider → (module the extra installs, extra name).
PROVIDER_EXTRAS = {
    "openai": ("openai", "openai"),
    "openai_compatible": ("openai", "openai"),
    "anthropic": ("anthropic", "anthropic"),
    "google": ("google.genai", "google"),
}
# Every extra → the module it installs, shared by the preflight and `nvrn doctor`.
EXTRA_MODULES = {extra: module for module, extra in PROVIDER_EXTRAS.values()} | {
    "postgres": "asyncpg",
    "telemetry": "opentelemetry.sdk",
}


class PreflightError(Exception):
    pass


def python_version() -> tuple[int, ...]:
    return tuple(sys.version_info[:3])


def module_available(name: str) -> bool:
    try:
        return find_spec(name) is not None
    except ModuleNotFoundError:  # parent package missing, e.g. `google` for `google.genai`
        return False


def check_python() -> None:
    if python_version() < MIN_PYTHON:
        want = ".".join(map(str, MIN_PYTHON))
        have = ".".join(map(str, python_version()))
        raise PreflightError(
            f"nuvaryn needs Python >= {want}, this is {have}. "
            f"Install it with: uv python install {want}"
        )


def missing_extras(settings: Settings) -> list[str]:
    """Extras that the settings use but that are not installed, in a stable order."""
    needed: dict[str, str] = {}
    chains = [*settings.models.roles.values(), *settings.models.embedding_roles.values()]
    if settings.models.offline:  # offline mode builds no provider
        chains = []
    for entry in (e for chain in chains for e in chain.chain):
        module, extra = PROVIDER_EXTRAS[entry.provider]
        needed[extra] = module
    if settings.database.url.startswith("postgresql"):
        needed["postgres"] = EXTRA_MODULES["postgres"]
    if settings.telemetry.enabled:
        needed["telemetry"] = EXTRA_MODULES["telemetry"]
    return sorted(extra for extra, module in needed.items() if not module_available(module))


def _has_pyproject(path: Path) -> bool:
    return (path / "pyproject.toml").is_file()


def install_command(
    extras: Sequence[str],
    *,
    prefix: Path = Path(sys.prefix),
    base_prefix: Path = Path(sys.base_prefix),
    is_project: Callable[[Path], bool] = _has_pyproject,
) -> str:
    """The command that adds `extras` for the way this nuvaryn was installed."""
    requirement = f'"nuvaryn[{",".join(extras)}]"'
    parts = prefix.parts
    # shortcut: detects uv's default tool and cache layouts only, extend for custom UV_TOOL_DIR
    if len(parts) >= 3 and parts[-3:-1] == ("uv", "tools"):
        return f"uv tool install {requirement}"
    if any(part.startswith("archive-v") for part in parts):  # uvx runs from uv's cache
        return f"uvx --from {requirement} nvrn"
    if prefix != base_prefix and is_project(prefix.parent):
        return f"uv add {requirement}"
    return f"pip install {requirement}"


def check_extras(settings: Settings) -> None:
    if missing := missing_extras(settings):
        raise PreflightError(
            "missing extras for the configured settings, install with:\n"
            f"  {install_command(missing)}"
        )
