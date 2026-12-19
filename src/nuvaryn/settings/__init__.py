"""Layered settings loader."""

from __future__ import annotations

import logging
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from nuvaryn.settings import sources
from nuvaryn.settings.models import Settings
from nuvaryn.settings.sources import Provenance
from nuvaryn.settings.validation import (
    SettingsError,
    SettingsIssue,
    cross_field_issues,
    misplaced_secrets,
    missing_bot_identities,
    safe_default_warnings,
    type_issues,
)

__all__ = [
    "LoadedSettings",
    "Provenance",
    "Settings",
    "SettingsError",
    "SettingsIssue",
    "load_settings",
]

DEFAULT_PROFILE = "dev"
_log = logging.getLogger("nuvaryn.settings")
_TOP_LEVEL = frozenset(Settings.model_fields)
_NO_CAP = Decimal("1e30")


@dataclass(frozen=True, slots=True)
class LoadedSettings:
    settings: Settings
    profile: str
    provenance: Mapping[str, Provenance]


def _without(leaves: sources.Leaves, bad: set[str]) -> Settings | None:
    """Settings with the invalid leaves at their defaults, to run cross-field rules.

    A missing or invalid daily cap, the only required leaf, gets a stand-in so the other rules
    still run: it is too high for the worst-case rule to fire against it.
    """

    def related(key: str) -> bool:
        return any(key == b or key.startswith(f"{b}.") or b.startswith(f"{key}.") for b in bad)

    data = sources.unflatten({k: v for k, (v, _) in leaves.items() if not related(k)})
    data.setdefault("budget", {}).setdefault("daily_cap_usd", _NO_CAP)
    try:
        return Settings.model_validate(data)
    except ValidationError:
        return None


def _is_provider_key(key: str) -> bool:
    return key.startswith("providers.") and key.endswith(".api_key")


def load_settings(
    root: Path | str = ".",
    *,
    env: Mapping[str, str] | None = None,
    cli: Mapping[str, Any] | None = None,
    profile: str | None = None,
    settings_file: Path | None = None,
    credentials_optional: bool = False,
) -> LoadedSettings:
    """Resolve every source, validate once and report all issues together.

    credentials_optional: a missing provider key is no issue, `nvrn doctor` reports it.
    """
    root = Path(root)
    env = os.environ if env is None else env
    profile = profile or env.get("NUVARYN_PROFILE") or DEFAULT_PROFILE

    path = settings_file or root / sources.SETTINGS_FILE
    try:
        base, overlays = sources.read_toml(path)
    except tomllib.TOMLDecodeError as exc:
        raise SettingsError([SettingsIssue(str(path), "toml", str(exc))]) from None
    overlay = overlays.get(profile, {})
    dotenv = sources.read_dotenv(root / ".env", _TOP_LEVEL) if profile == DEFAULT_PROFILE else {}
    secrets_dir = env.get("NUVARYN_SECRETS_DIR")
    secret_files = sources.read_secret_files(Path(secrets_dir), _TOP_LEVEL) if secrets_dir else {}
    leaves = sources.merge(
        base,
        overlay,
        dotenv,
        sources.read_env(env, _TOP_LEVEL),
        secret_files,
        sources.read_cli(cli or {}),
    )
    if profile == "test":
        leaves["models.offline"] = (True, Provenance("profile:test (forced)"))

    # a secret in a profile not selected now is still a secret committed to the file
    issues = [i for name, o in overlays.items() if name != profile for i in misplaced_secrets(o)]
    issues += misplaced_secrets(leaves)
    for issue in issues:
        leaves.pop(issue.key, None)  # never validate, echo or keep a misplaced secret
    provenance = {key: prov for key, (_, prov) in leaves.items()}
    data = sources.unflatten({k: v for k, (v, _) in leaves.items()})
    data.setdefault("budget", {})  # report the missing leaf budget.daily_cap_usd, not the table
    try:
        settings = Settings.model_validate(data)
    except ValidationError as exc:
        invalid = type_issues(exc, provenance)
        issues += invalid
        settings = _without(leaves, {i.key for i in invalid})
        if settings is None:
            raise SettingsError(issues) from None
    reported = {i.key for i in issues}
    issues += [
        i
        for i in cross_field_issues(settings, provenance)
        if i.key not in reported and not (credentials_optional and _is_provider_key(i.key))
    ]
    no_bot = missing_bot_identities(settings)
    if profile == "prod":
        # Self-authored events would loop through the agent: refuse to run like this
        issues += [
            SettingsIssue(key, "missing", "required under the prod profile") for key in no_bot
        ]
    if issues:
        raise SettingsError(issues)

    for warning in safe_default_warnings(settings):
        _log.warning(warning)
    for key in no_bot:
        _log.warning("%s is not set: events from the bot itself are not dropped", key)
    for key, _ in sources.flatten(settings.model_dump()):
        key = key.replace("agents.entries.", "agents.", 1)
        parts = sources.split_path(key)[:-1]
        while parts and sources.join_path(parts) not in provenance:
            parts.pop()  # a leaf inside a JSON-valued variable comes from that variable
        parent = provenance.get(sources.join_path(parts)) if parts else None
        provenance.setdefault(key, parent or Provenance("default"))
    return LoadedSettings(settings, profile, provenance)
