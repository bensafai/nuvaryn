"""HTTP clients for one GitHub instance, one per credential."""

from __future__ import annotations

import httpx
from pydantic import SecretStr

from nuvaryn.settings.models import GitHubInstance

API_VERSION = "2022-11-28"


def github_client(
    instance: GitHubInstance,
    token: SecretStr,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout_s: float = 30,
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=instance.base_url,
        headers={
            "Authorization": f"Bearer {token.get_secret_value()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
        },
        transport=transport,
        timeout=timeout_s,
    )
