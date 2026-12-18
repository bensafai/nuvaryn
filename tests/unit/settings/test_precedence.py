"""Settings precedence."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from nuvaryn.settings import load_settings

TOML = """
[budget]
daily_cap_usd = "5.00"

[worker]
run_slots = 2
claim_poll_s = 2.0

[profile.prod.worker]
run_slots = 3
heartbeat_s = 10

[profile.prod.logging]
level = "WARNING"
"""


def test_defaults_apply_when_nothing_is_set(project: Callable[..., Path]) -> None:
    loaded = load_settings(project(TOML), env={})
    assert loaded.settings.worker.lease_s == 120
    assert loaded.provenance["worker.lease_s"].layer == "default"


def test_toml_base_overrides_defaults_and_records_line(project: Callable[..., Path]) -> None:
    root = project(TOML)
    loaded = load_settings(root, env={})
    assert loaded.settings.worker.run_slots == 2
    prov = loaded.provenance["worker.run_slots"]
    assert (prov.layer, prov.file, prov.line) == ("toml", str(root / "nuvaryn.toml"), 6)


def test_profile_overrides_base_and_is_selected_by_env(project: Callable[..., Path]) -> None:
    loaded = load_settings(project(TOML), env={"NUVARYN_PROFILE": "prod"})
    assert loaded.profile == "prod"
    assert loaded.settings.worker.run_slots == 3
    assert loaded.settings.worker.claim_poll_s == 2.0  # deep merge keeps base keys
    assert loaded.settings.logging.level == "WARNING"
    assert loaded.provenance["worker.run_slots"].layer == "profile:prod"
    assert loaded.provenance["worker.run_slots"].line == 10


def test_env_overrides_profile(project: Callable[..., Path]) -> None:
    env = {"NUVARYN_PROFILE": "prod", "NUVARYN_WORKER__RUN_SLOTS": "8"}
    loaded = load_settings(project(TOML), env=env)
    assert loaded.settings.worker.run_slots == 8
    assert loaded.provenance["worker.run_slots"].layer == "env"
    assert loaded.provenance["worker.run_slots"].file == "NUVARYN_WORKER__RUN_SLOTS"


def test_cli_overrides_env(project: Callable[..., Path]) -> None:
    loaded = load_settings(
        project(TOML), env={"NUVARYN_WORKER__RUN_SLOTS": "8"}, cli={"worker.run_slots": 9}
    )
    assert loaded.settings.worker.run_slots == 9
    assert loaded.provenance["worker.run_slots"].layer == "cli"


def test_profile_argument_beats_env_variable(project: Callable[..., Path]) -> None:
    loaded = load_settings(project(TOML), env={"NUVARYN_PROFILE": "dev"}, profile="prod")
    assert loaded.settings.worker.run_slots == 3


def test_default_profile_is_dev(project: Callable[..., Path]) -> None:
    assert load_settings(project(TOML), env={}).profile == "dev"


def test_dotenv_is_read_only_in_dev(project: Callable[..., Path]) -> None:
    root = project(TOML)
    (root / ".env").write_text("NUVARYN_WORKER__RUN_SLOTS=7\n", encoding="utf-8")
    assert load_settings(root, env={}).settings.worker.run_slots == 7
    assert load_settings(root, env={}, profile="prod").settings.worker.run_slots == 3
    real = load_settings(root, env={"NUVARYN_WORKER__RUN_SLOTS": "6"})
    assert real.settings.worker.run_slots == 6  # real environment beats .env


def test_unknown_env_variables_are_ignored(project: Callable[..., Path]) -> None:
    env = {"NUVARYN_TEST_POSTGRES_URL": "postgresql://x", "NUVARYN_SECRETS_DIR": "/nope"}
    load_settings(project(TOML), env=env)


def test_loading_never_imports_project_code(project: Callable[..., Path]) -> None:
    root = project(
        TOML + '\n[agents]\nenabled = ["boom"]\n[agents.boom]\ncontract = "boomapp.c:CONTRACT"\n'
    )
    (root / "boomapp").mkdir()
    (root / "boomapp" / "__init__.py").write_text("raise RuntimeError('imported')\n")
    (root / "boomapp" / "c.py").write_text("raise RuntimeError('imported')\n")
    sys.path.insert(0, str(root))
    try:
        loaded = load_settings(root, env={})
    finally:
        sys.path.remove(str(root))
    assert "boomapp" not in sys.modules
    assert loaded.settings.agents.entries["boom"].contract == "boomapp.c:CONTRACT"
