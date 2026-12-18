"""Control API token auth."""

# No `from __future__ import annotations`: FastAPI must resolve the route-local `auth` dependency.
from pathlib import Path
from typing import Annotated

import httpx
import pytest
from fastapi import Depends, FastAPI

from nuvaryn.api.auth import TokenAuth, install_error_handlers
from nuvaryn.settings import SettingsError, load_settings
from nuvaryn.settings.models import ApiSettings

TOKENS = ApiSettings.model_validate(
    {
        "tokens": {
            "viewer": {"scope": "read", "values": ["r-1"]},
            "ops": {"scope": "approve", "values": ["old-a", "new-a"]},
        }
    }
).tokens


@pytest.fixture
def calls() -> list[str]:
    return []


@pytest.fixture
def client(calls: list[str]) -> httpx.AsyncClient:
    app = FastAPI()
    install_error_handlers(app)
    auth = TokenAuth(TOKENS)

    @app.get("/read")
    async def read(name: Annotated[str, Depends(auth.require("read"))]) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"name": name}

    @app.post("/write")
    async def write(name: Annotated[str, Depends(auth.require("approve"))]) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        calls.append(name)
        return {"name": name}

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _bearer(value: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {value}"}


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Basic b3Bz"}, {"Authorization": "Bearer"}]
)
async def test_missing_or_malformed_header_is_unauthenticated(
    client: httpx.AsyncClient, calls: list[str], headers: dict[str, str]
) -> None:
    response = await client.post("/write", headers=headers)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "unauthenticated"
    assert calls == []


async def test_unknown_token_is_invalid_token(client: httpx.AsyncClient, calls: list[str]) -> None:
    response = await client.post("/write", headers=_bearer("nope"))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"
    assert calls == []


async def test_read_scope_cannot_approve(client: httpx.AsyncClient, calls: list[str]) -> None:
    response = await client.post("/write", headers=_bearer("r-1"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "insufficient_scope"
    assert calls == []


async def test_both_scopes_can_read(client: httpx.AsyncClient) -> None:
    for value, name in (("r-1", "viewer"), ("new-a", "ops")):
        response = await client.get("/read", headers=_bearer(value))
        assert response.status_code == 200
        assert response.json() == {"name": name}


async def test_overlap_window_accepts_old_and_new_value_as_the_token_name(
    client: httpx.AsyncClient, calls: list[str]
) -> None:
    for value in ("old-a", "new-a"):
        assert (await client.post("/write", headers=_bearer(value))).status_code == 200
    assert calls == ["ops", "ops"]


def _project(tmp_path: Path, extra: str = "") -> Path:
    (tmp_path / "nuvaryn.toml").write_text(
        f'[budget]\ndaily_cap_usd = "5"\n[api.tokens.ops]\nscope = "approve"\n{extra}',
        encoding="utf-8",
    )
    return tmp_path


def test_token_values_come_from_env(tmp_path: Path) -> None:
    env = {"NUVARYN_API__TOKENS__OPS__VALUES": '["old", "new"]'}
    token = load_settings(_project(tmp_path), env=env).settings.api.tokens["ops"]
    assert token.scope == "approve"
    assert [v.get_secret_value() for v in token.values] == ["old", "new"]


def test_token_values_in_toml_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(SettingsError) as exc:
        load_settings(_project(tmp_path, 'values = ["v"]\n'), env={})
    assert "api.tokens.ops.values" in {i.key for i in exc.value.issues}


def test_more_than_two_values_are_rejected(tmp_path: Path) -> None:
    env = {"NUVARYN_API__TOKENS__OPS__VALUES": '["a", "b", "c"]'}
    with pytest.raises(SettingsError):
        load_settings(_project(tmp_path), env=env)
