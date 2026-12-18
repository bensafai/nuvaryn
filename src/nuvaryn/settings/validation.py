"""Secret placement, type errors and cross-field rules, reported together."""

from __future__ import annotations

import types
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Union, get_args, get_origin
from urllib.parse import urlsplit

from pydantic import BaseModel, SecretStr, ValidationError

from nuvaryn.settings.models import AgentEntry, AgentsSettings, Settings
from nuvaryn.settings.sources import Leaves, Provenance, join_path, split_path

SECRET_LAYERS = frozenset({"env", "dotenv", "secret_file"})


@dataclass(frozen=True, slots=True)
class SettingsIssue:
    key: str
    source: str
    message: str


class SettingsError(Exception):
    def __init__(self, issues: list[SettingsIssue]) -> None:
        self.issues = issues
        super().__init__(
            "invalid settings:\n"
            + "\n".join(f"  {i.key} ({i.source}): {i.message}" for i in issues)
        )


def _unwrap_optional(ann: Any) -> Any:
    if get_origin(ann) in (Union, types.UnionType):
        args = [a for a in get_args(ann) if a is not type(None)]
        return args[0] if len(args) == 1 else ann
    return ann


def _annotation_at(path: str) -> Any:
    """Field type at a dotted settings path, or None when the path leaves the model tree."""
    ann: Any = Settings
    parts = split_path(path)
    i = 0
    while i < len(parts):
        ann = _unwrap_optional(ann)
        if get_origin(ann) is dict:
            ann, i = get_args(ann)[1], i + 1
        elif isinstance(ann, type) and issubclass(ann, BaseModel):
            fields = ann.model_fields
            if parts[i] in fields:
                ann, i = fields[parts[i]].annotation, i + 1
            elif ann is AgentsSettings:
                ann = dict[str, AgentEntry]  # `[agents.<name>]` lives in `entries`
            else:
                return None
        else:
            return None
    return _unwrap_optional(ann)


def misplaced_secrets(leaves: Leaves) -> list[SettingsIssue]:
    """Secrets are accepted only from environment variables and secret files."""
    return [
        SettingsIssue(
            key, prov.describe(), "secrets are accepted only from NUVARYN_* env or secret files"
        )
        for key, (_, prov) in leaves.items()
        if prov.layer not in SECRET_LAYERS and _annotation_at(key) in (SecretStr, list[SecretStr])
    ]


def _source(provenance: Mapping[str, Provenance], key: str) -> str:
    parts = split_path(key)
    while parts:
        if (prov := provenance.get(join_path(parts))) is not None:
            return prov.describe()
        parts.pop()
    return "default"


def type_issues(exc: ValidationError, provenance: Mapping[str, Provenance]) -> list[SettingsIssue]:
    issues: list[SettingsIssue] = []
    for err in exc.errors(include_input=False):
        loc = [str(p) for p in err["loc"]]
        if loc[:2] == ["agents", "entries"]:
            loc.pop(1)
        key = join_path(loc)
        if err["type"] == "missing":
            ann = _annotation_at(key)
            expected = ann.__name__ if isinstance(ann, type) else str(ann)
            issues.append(SettingsIssue(key, "missing", f"required, expected {expected}"))
        else:
            source = _source(provenance, key)
            issues.append(SettingsIssue(key, source, f"{err['msg']} [{err['type']}]"))
    return issues


def cross_field_issues(s: Settings, provenance: Mapping[str, Provenance]) -> list[SettingsIssue]:
    found: list[tuple[str, str]] = []
    longest = max(s.executor.call_timeout_s, s.models.request_timeout_s)
    if not s.worker.lease_s > longest:
        found.append(
            ("worker.lease_s", f"must exceed the longest external-call timeout {longest}s")
        )
    if s.worker.heartbeat_s * 3 > s.worker.lease_s:
        found.append(("worker.heartbeat_s", "must be at most worker.lease_s / 3"))
    for name in s.agents.enabled:
        worst = s.agents.entries[name].limits.worst_case_usd
        if worst is not None and worst > s.budget.daily_cap_usd:
            found.append((f"agents.{name}.limits.worst_case_usd", "exceeds budget.daily_cap_usd"))
    if not s.models.offline:
        chains = [*s.models.roles.values(), *s.models.embedding_roles.values()]
        needed = {e.provider for c in chains for e in c.chain if e.provider != "openai_compatible"}
        for p in sorted(needed):
            if (cfg := s.providers.get(p)) is None or cfg.api_key is None:
                found.append((f"providers.{p}.api_key", "required unless models.offline is true"))
    if urlsplit(s.database.url).password is not None:
        found.append(("database.url", "must not contain a password, set database.password"))
    return [SettingsIssue(key, _source(provenance, key), msg) for key, msg in found]


def missing_bot_identities(s: Settings) -> list[str]:
    """Keys of webhook source instances without a bot identity: self-events cannot drop."""
    return [
        f"ingestion.bot_identities.{source}:{instance}"
        for source, instances in sorted(s.ingestion.sources.items())
        for instance in sorted(instances)
        if not s.ingestion.bot_identities.get(f"{source}:{instance}")
    ]


# Safe defaults an operator may disable, with a warning at every startup.
SAFE_DEFAULTS = (
    "budget.breaker_enabled",
    "ingestion.self_event_drop",
    "dispatch.coalescing",
    "dispatch.cooldown_enabled",
    "dispatch.cap_enabled",
)


def safe_default_warnings(s: Settings) -> list[str]:
    warnings: list[str] = []
    for path in SAFE_DEFAULTS:
        section, name = path.split(".")
        if getattr(getattr(s, section), name) is False:
            warnings.append(f"{path} is disabled: a safe default is off")
    if s.dispatch.cooldown_s == 0:
        warnings.append("dispatch.cooldown_s is 0: the cooldown safe default is off")
    return warnings
