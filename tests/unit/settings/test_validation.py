"""Settings validation."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import ValidationError

from nuvaryn.settings import SettingsError, load_settings
from nuvaryn.settings.models import WebhookSourceSettings


def _issues(root: Path, **kw: object) -> dict[str, str]:
    with pytest.raises(SettingsError) as exc:
        load_settings(root, **kw)  # type: ignore[arg-type]
    return {i.key: f"{i.source}: {i.message}" for i in exc.value.issues}


def test_all_errors_reported_at_once_with_key_source_and_type(
    project: Callable[..., Path],
) -> None:
    root = project('[budget]\ndaily_cap_usd = "5"\n[worker]\nrun_slots = "many"\n')
    issues = _issues(root, env={"NUVARYN_EXECUTOR__MAX_ATTEMPTS": "lots"})
    assert set(issues) == {"worker.run_slots", "executor.max_attempts"}
    assert issues["worker.run_slots"].startswith(f"toml {root / 'nuvaryn.toml'}:4")
    assert "integer" in issues["worker.run_slots"]
    assert issues["executor.max_attempts"].startswith("env NUVARYN_EXECUTOR__MAX_ATTEMPTS")


def test_missing_keys_name_the_source_missing_and_the_expected_type(
    project: Callable[..., Path],
) -> None:
    issues = _issues(project("[worker]\nrun_slots = 1\n"), env={})
    assert issues["budget.daily_cap_usd"].startswith("missing: ")
    assert "Decimal" in issues["budget.daily_cap_usd"]


def test_cross_field_errors_are_reported_together_with_type_errors(
    project: Callable[..., Path],
) -> None:
    toml = '[budget]\ndaily_cap_usd = "5"\n[worker]\nrun_slots = "many"\nheartbeat_s = 50\n'
    issues = _issues(project(toml), env={})
    assert set(issues) == {"worker.run_slots", "worker.heartbeat_s"}
    assert "worker.lease_s / 3" in issues["worker.heartbeat_s"]


def test_cross_field_and_prod_rules_run_when_the_daily_cap_is_missing_or_invalid(
    project: Callable[..., Path],
) -> None:
    env = {"NUVARYN_INGESTION__SOURCES__GITHUB__MAIN__SECRETS": '["s"]'}
    for budget in ("", '[budget]\ndaily_cap_usd = "lots"\n'):
        issues = _issues(project(f"{budget}[worker]\nheartbeat_s = 50\n"), env=env, profile="prod")
        assert set(issues) == {
            "budget.daily_cap_usd",
            "worker.heartbeat_s",
            "ingestion.bot_identities.github:main",
        }


def test_unknown_key_fails(project: Callable[..., Path]) -> None:
    issues = _issues(project('[budget]\ndaily_cap_usd = "5"\n[worker]\nslots = 1\n'), env={})
    assert "worker.slots" in issues


def test_daily_cap_has_no_default(project: Callable[..., Path]) -> None:
    assert "budget.daily_cap_usd" in _issues(project("[worker]\nrun_slots = 1\n"), env={})


def test_secret_in_toml_fails_with_name_and_file(project: Callable[..., Path]) -> None:
    root = project('[budget]\ndaily_cap_usd = "5"\n[providers.openai]\napi_key = "sk-x"\n')
    issues = _issues(root, env={})
    assert "providers.openai.api_key" in issues
    assert str(root / "nuvaryn.toml") in issues["providers.openai.api_key"]
    assert "sk-x" not in str(issues)


def test_secret_under_a_quoted_toml_key_fails_with_its_line(project: Callable[..., Path]) -> None:
    toml = '[budget]\ndaily_cap_usd = "5"\n[integrations.github."github.com"]\nwrite_token = "w"\n'
    root = project(toml)
    issues = _issues(root, env={})
    assert issues == {
        'integrations.github."github.com".write_token': f"toml {root / 'nuvaryn.toml'}:4: "
        "secrets are accepted only from NUVARYN_* env or secret files"
    }


def test_secret_in_a_profile_that_is_not_selected_fails(project: Callable[..., Path]) -> None:
    root = project(
        '[budget]\ndaily_cap_usd = "5"\n[profile.prod.providers.openai]\napi_key = "sk"\n'
    )
    issues = _issues(root, env={}, profile="dev")
    assert issues["providers.openai.api_key"].startswith(f"profile:prod {root / 'nuvaryn.toml'}:4")


def test_a_quoted_toml_key_keeps_its_dots(project: Callable[..., Path]) -> None:
    toml = (
        '[budget]\ndaily_cap_usd = "5"\n'
        '[integrations.github."github.com"]\nbase_url = "https://ghe.example/api"\n'
    )
    loaded = load_settings(project(toml), env={})
    assert loaded.settings.integrations.github["github.com"].base_url == "https://ghe.example/api"
    key = 'integrations.github."github.com".base_url'
    assert loaded.provenance[key].line == 4


def test_secret_from_env_is_accepted(project: Callable[..., Path]) -> None:
    loaded = load_settings(project(), env={"NUVARYN_PROVIDERS__OPENAI__API_KEY": "sk-x"})
    key = loaded.settings.providers["openai"].api_key
    assert key is not None
    assert key.get_secret_value() == "sk-x"


def test_webhook_secrets_in_toml_fail(project: Callable[..., Path]) -> None:
    toml = '[budget]\ndaily_cap_usd = "5"\n[ingestion.sources.github.main]\nsecrets = ["s"]\n'
    assert "ingestion.sources.github.main.secrets" in _issues(project(toml), env={})


def test_database_password_in_toml_fails(project: Callable[..., Path]) -> None:
    toml = '[budget]\ndaily_cap_usd = "5"\n[database]\npassword = "pw"\n'
    assert "secrets are accepted only" in _issues(project(toml), env={})["database.password"]


def test_webhook_secrets_from_env_allow_an_overlap_of_two(project: Callable[..., Path]) -> None:
    key = "NUVARYN_INGESTION__SOURCES__GITHUB__MAIN__SECRETS"
    loaded = load_settings(project(), env={key: '["old", "new"]'})
    secrets = loaded.settings.ingestion.sources["github"]["main"].secrets
    assert [v.get_secret_value() for v in secrets] == ["old", "new"]
    assert "ingestion.sources.github.main.secrets" in _issues(
        project(), env={key: '["a", "b", "c"]'}
    )


def test_database_url_with_password_fails(project: Callable[..., Path]) -> None:
    toml = '[budget]\ndaily_cap_usd = "5"\n[database]\nurl = "postgresql+asyncpg://u:pw@h/db"\n'
    issues = _issues(project(toml), env={})
    assert "database.url" in issues
    assert "pw" not in issues["database.url"]


def test_worst_case_above_daily_cap_fails(project: Callable[..., Path]) -> None:
    toml = (
        '[budget]\ndaily_cap_usd = "1.00"\n[agents]\nenabled = ["a"]\n'
        '[agents.a]\ncontract = "m:C"\n[agents.a.limits]\nworst_case_usd = "2.00"\n'
    )
    assert "agents.a.limits.worst_case_usd" in _issues(project(toml), env={})


def test_lease_must_exceed_longest_call_timeout(project: Callable[..., Path]) -> None:
    env = {"NUVARYN_WORKER__LEASE_S": "60", "NUVARYN_WORKER__HEARTBEAT_S": "10"}
    issues = _issues(project(), env=env)
    assert set(issues) == {"worker.lease_s"}  # models.request_timeout_s defaults to 60


def test_heartbeat_at_most_a_third_of_lease_and_both_cross_errors_reported(
    project: Callable[..., Path],
) -> None:
    env = {"NUVARYN_WORKER__LEASE_S": "30", "NUVARYN_WORKER__HEARTBEAT_S": "20"}
    assert set(_issues(project(), env=env)) == {"worker.lease_s", "worker.heartbeat_s"}


def test_provider_key_required_unless_offline(project: Callable[..., Path]) -> None:
    toml = (
        '[budget]\ndaily_cap_usd = "5"\n'
        '[models.roles.default]\nchain = [{ provider = "openai", model = "m" }]\n'
    )
    root = project(toml)
    assert "providers.openai.api_key" in _issues(root, env={})
    assert load_settings(root, env={"NUVARYN_MODELS__OFFLINE": "true"})


def test_test_profile_forces_offline(project: Callable[..., Path]) -> None:
    root = project('[budget]\ndaily_cap_usd = "5"\n[models]\noffline = false\n')
    loaded = load_settings(root, env={"NUVARYN_MODELS__OFFLINE": "false"}, profile="test")
    assert loaded.settings.models.offline is True
    assert loaded.provenance["models.offline"].layer == "profile:test (forced)"


def test_missing_settings_file_uses_defaults(tmp_path: Path) -> None:
    loaded = load_settings(tmp_path, env={"NUVARYN_BUDGET__DAILY_CAP_USD": "3"})
    assert str(loaded.settings.budget.daily_cap_usd) == "3"


def test_timezones_must_be_iana_names(project: Callable[..., Path]) -> None:
    toml = '[budget]\ndaily_cap_usd = "5"\ntimezone = "Mars/Olympus"\n'
    issues = _issues(project(toml), env={"NUVARYN_SCHEDULES__TIMEZONE_DEFAULT": "CEST+2"})
    assert set(issues) == {"budget.timezone", "schedules.timezone_default"}
    assert "IANA" in issues["budget.timezone"]
    berlin = project('[budget]\ndaily_cap_usd = "5"\ntimezone = "Europe/Berlin"\n')
    assert load_settings(berlin, env={}).settings.budget.timezone == "Europe/Berlin"


def test_a_toml_syntax_error_is_a_settings_issue_with_file_and_line(
    project: Callable[..., Path],
) -> None:
    root = project('[budget]\ndaily_cap_usd = "5"\n[budget]\n')  # a table declared twice
    issues = _issues(root, env={})
    assert list(issues) == [str(root / "nuvaryn.toml")]
    assert "line 3" in issues[str(root / "nuvaryn.toml")]


@pytest.mark.parametrize("secret", ["", "  "])
def test_a_blank_webhook_secret_is_refused(secret: str) -> None:
    with pytest.raises(ValidationError, match="blank"):
        WebhookSourceSettings.model_validate({"secrets": ["a-real-secret", secret]})
