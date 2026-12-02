"""A GitHub App client wired to ``respx`` routes: no real GitHub calls in tests (testing.md)."""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import respx
from cryptography.hazmat.primitives import serialization

from app.services.github_client import GitHubAppClient
from tests.oidc_keys import _private_key

API = "https://api.github.com"
APP_ID = 4242
INSTALLATION_TOKEN = "ghs_test_installation_token"  # noqa: S105 (fake)
CLIENT_ID = "Iv23liTestClient"
CLIENT_SECRET = "test-client-secret"  # noqa: S105 (fake)
USER_TOKEN = "ghu_test_user_token"  # noqa: S105 (fake)


def private_key_pem() -> str:
    return (
        _private_key("github-app")
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )


def public_key() -> Any:
    return _private_key("github-app").public_key()


def make_client(**kwargs: Any) -> GitHubAppClient:
    """A client with the OAuth client configured; its OAuth host is the mocked API host, so one
    ``respx`` router serves both (``/login/oauth/access_token``).
    """
    options: dict[str, Any] = {
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "web_url": API,
    } | kwargs
    return GitHubAppClient(APP_ID, private_key_pem(), retry_wait_seconds=0, **options)


def token_route(gh: respx.MockRouter, installation_id: int) -> respx.Route:
    expires = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    return gh.post(f"/app/installations/{installation_id}/access_tokens").mock(
        return_value=httpx.Response(201, json={"token": INSTALLATION_TOKEN, "expires_at": expires})
    )


def run_json(
    run_id: int,
    title: str,
    *,
    status: str = "completed",
    conclusion: str | None = "success",
    path: str = ".github/workflows/deploy.yml",
    event: str = "workflow_dispatch",
    head_branch: str = "main",
) -> dict[str, Any]:
    return {
        "id": run_id,
        "event": event,
        "head_branch": head_branch,
        "status": status,
        "conclusion": conclusion,
        "display_title": title,
        "path": path,
        "html_url": f"https://github.com/octo/repo/actions/runs/{run_id}",
    }


def repo_json(number: int, **overrides: Any) -> dict[str, Any]:
    """One repository of ``GET /installation/repositories``."""
    return {
        "id": number,
        "name": f"repo-{number}",
        "owner": {"login": "octo"},
        "default_branch": "main",
        "private": False,
        "archived": False,
    } | overrides
