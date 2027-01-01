"""Settings model tree."""

from __future__ import annotations

import getpass
from decimal import Decimal
from typing import Annotated, Any, Literal, cast
from zoneinfo import ZoneInfo

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict


def _iana(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ValueError, KeyError):  # ZoneInfoNotFoundError is a KeyError
        raise ValueError(f"not an IANA time zone name: {name!r}") from None
    return name


IanaZone = Annotated[str, AfterValidator(_iana)]


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DatabaseSettings(_Section):
    url: str = "sqlite+aiosqlite:///./var/ledger.db"
    password: SecretStr | None = None


class AgentLimits(_Section):
    """Numeric overrides of the contract's RunLimits. None keeps the contract value."""

    max_requests: int | None = Field(default=None, gt=0)
    max_tool_calls: int | None = Field(default=None, gt=0)
    max_input_tokens: int | None = Field(default=None, gt=0)
    max_output_tokens: int | None = Field(default=None, gt=0)
    max_output_tokens_per_request: int | None = Field(default=None, gt=0)
    max_wall_time_s: int | None = Field(default=None, gt=0)
    worst_case_usd: Decimal | None = Field(default=None, gt=0)
    max_attempts: int | None = Field(default=None, gt=0)


class AgentEntry(_Section):
    contract: str
    limits: AgentLimits = AgentLimits()


class AgentsSettings(_Section):
    """`[agents]` holds `enabled` plus one sub-table per agent, collected into `entries`."""

    enabled: list[str] = []
    entries: dict[str, AgentEntry] = {}

    @model_validator(mode="before")
    @classmethod
    def _collect_entries(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        raw = dict(cast("dict[str, Any]", data))
        if "entries" in raw:
            return raw
        return {"enabled": raw.pop("enabled", []), "entries": raw}

    @model_validator(mode="after")
    def _enabled_have_entries(self) -> AgentsSettings:
        missing = [name for name in self.enabled if name not in self.entries]
        if missing:
            raise ValueError(f"enabled agents without a [agents.<name>] table: {missing}")
        return self


class PriceSettings(_Section):
    input_per_mtok: Decimal = Field(ge=0)
    output_per_mtok: Decimal = Field(ge=0)
    cache_write_per_mtok: Decimal | None = Field(default=None, ge=0)  # unset: the input rate


class BudgetSettings(_Section):
    daily_cap_usd: Decimal = Field(gt=0)
    timezone: IanaZone = "UTC"
    fallback_price: PriceSettings | None = None
    breaker_enabled: bool = True


Provider = Literal["openai", "anthropic", "google", "openai_compatible"]


class ModelEntry(_Section):
    provider: Provider
    model: str
    base_url: str | None = None
    max_output_tokens: int | None = Field(default=None, gt=0)
    ceiling_enforced: bool = False

    @model_validator(mode="after")
    def _compatible_rules(self) -> ModelEntry:
        if self.ceiling_enforced and self.provider != "openai_compatible":
            raise ValueError("ceiling_enforced is allowed only for openai_compatible")
        if self.provider == "openai_compatible" and not self.base_url:
            # without it the OpenAI client reads OPENAI_BASE_URL or calls api.openai.com
            raise ValueError("openai_compatible needs base_url")
        return self


class RoleChain(_Section):
    chain: list[ModelEntry] = Field(min_length=1)


class ModelsSettings(_Section):
    offline: bool = False
    request_timeout_s: float = Field(default=60, gt=0)
    roles: dict[str, RoleChain] = {}
    embedding_roles: dict[str, RoleChain] = {}
    prices: dict[str, dict[str, PriceSettings]] = {}


class ProviderSettings(_Section):
    api_key: SecretStr | None = None


class DispatchSettings(_Section):
    poll_interval_s: float = Field(default=1.0, gt=0)
    batch_size: int = Field(default=50, gt=0)
    guard_warn_ms: int = Field(default=50, gt=0)
    coalescing: bool = True
    cooldown_s: int = Field(default=300, ge=0)
    cooldown_enabled: bool = True
    daily_run_cap: int = Field(default=10, gt=0)
    cap_enabled: bool = True


class WebhookSourceSettings(_Section):
    secrets: list[SecretStr] = Field(min_length=1, max_length=2)  # overlap window

    @field_validator("secrets")
    @classmethod
    def _not_blank(cls, secrets: list[SecretStr]) -> list[SecretStr]:
        if not all(s.get_secret_value().strip() for s in secrets):
            raise ValueError("a blank secret lets anyone sign webhooks")
        return secrets


class IngestionSettings(_Section):
    bot_identities: dict[str, list[str]] = {}  # `<source>:<instance>` -> logins
    self_event_drop: bool = True
    sources: dict[str, dict[str, WebhookSourceSettings]] = {}


class SchedulesSettings(_Section):
    timezone_default: IanaZone = "UTC"


class ApiToken(_Section):
    scope: Literal["read", "approve"]
    values: list[SecretStr] = Field(min_length=1, max_length=2)  # overlap window


class ApiSettings(_Section):
    host: str = "127.0.0.1"
    port: int = Field(default=8000, gt=0, lt=65536)
    max_body_bytes: int = Field(default=26_214_400, gt=0)
    tokens: dict[str, ApiToken] = {}  # the name is the decider identity


class GitHubInstance(_Section):
    base_url: str = "https://api.github.com"
    read_token: SecretStr | None = None  # the agent's read client
    write_token: SecretStr | None = None  # executor adapters only


class IntegrationsSettings(_Section):
    github: dict[str, GitHubInstance] = {}  # instance name, e.g. `github.com`


class WorkerSettings(_Section):
    run_slots: int = Field(default=4, gt=0)
    executor_slots: int = Field(default=4, gt=0)
    claim_poll_s: float = Field(default=1.0, gt=0)
    lease_s: int = Field(default=120, gt=0)
    heartbeat_s: int = Field(default=20, gt=0)
    shutdown_grace_s: int = Field(default=30, ge=0)


class ExecutorSettings(_Section):
    call_timeout_s: float = Field(default=30, gt=0)
    max_attempts: int = Field(default=5, gt=0, le=100)
    backoff_base_s: float = Field(default=2, gt=0, le=86_400)
    backoff_cap_s: float = Field(default=300, gt=0, le=86_400)


class ApprovalsSettings(_Section):
    expiry_h: int = Field(default=72, gt=0, le=8_760)  # one year
    expiry_sweep: bool = True


class HousekeepingSettings(_Section):
    interval_s: int = Field(default=60, gt=0)


class HooksSettings(_Section):
    module: str | None = None  # imported at worker and API start
    timeout_s: float = Field(default=5, gt=0)


class RetentionSettings(_Section):
    days: int = Field(default=30, ge=1)  # content older than this is cleared


class TelemetrySettings(_Section):
    enabled: bool = False  # needs the `telemetry` extra
    otlp_endpoint: str | None = None  # None: the OTLP exporter default or OTEL_* env


def _os_user() -> str:
    """The OS user name, empty where there is none, such as a container with an arbitrary UID."""
    try:
        return getpass.getuser()
    except (OSError, ImportError, KeyError):  # before Python 3.13 not only OSError
        return ""


class CliSettings(_Section):
    operator_identity: str = Field(default_factory=_os_user)


class LoggingSettings(_Section):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    format: Literal["json", "text"] = "json"


class DevSettings(_Section):
    reload: bool = True


class Settings(BaseSettings):
    """Root of the settings tree. Built only by `load_settings`, never from the process env."""

    model_config = SettingsConfigDict(extra="forbid")

    database: DatabaseSettings = DatabaseSettings()
    agents: AgentsSettings = AgentsSettings()
    budget: BudgetSettings
    models: ModelsSettings = ModelsSettings()
    providers: dict[str, ProviderSettings] = {}
    ingestion: IngestionSettings = IngestionSettings()
    dispatch: DispatchSettings = DispatchSettings()
    schedules: SchedulesSettings = SchedulesSettings()
    api: ApiSettings = ApiSettings()
    integrations: IntegrationsSettings = IntegrationsSettings()
    worker: WorkerSettings = WorkerSettings()
    executor: ExecutorSettings = ExecutorSettings()
    approvals: ApprovalsSettings = ApprovalsSettings()
    housekeeping: HousekeepingSettings = HousekeepingSettings()
    hooks: HooksSettings = HooksSettings()
    retention: RetentionSettings = RetentionSettings()
    telemetry: TelemetrySettings = TelemetrySettings()
    cli: CliSettings = CliSettings()
    logging: LoggingSettings = LoggingSettings()
    dev: DevSettings = DevSettings()

    def override(self, **changes: Any) -> Settings:
        """Copy with nested changes, `worker__run_slots=8` style, validated again."""
        data = self.model_dump()
        for key, value in changes.items():
            node = data
            *parents, last = key.split("__")
            for part in parents:
                node = node[part]
            node[last] = value
        return type(self).model_validate(data)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # The loader resolves every source itself to keep provenance.
        return (init_settings,)
