"""The GitHub App client: the worker's only way to reach GitHub (ADR-0001). Never used by the API
process.

- Authenticates as the App with a short-lived RS256 JWT (PyJWT), then exchanges it for an
  **installation token**, cached per installation until 5 minutes before it expires.
- Every call has explicit timeouts and a few quick ``tenacity`` retries for transient failures
  (network errors, 5xx, rate limits). Anything still failing raises ``GitHubTransientError``, so
  the job runner retries the job with its own backoff. Refusals that a retry can't fix (401,
  403, 404, 422) raise ``GitHubPermanentError``.
- Errors carry the HTTP status only, never a response body or token: their class is what the
  job runner logs.
- Path segments that come from the database (owner, repository, workflow file) are
  percent-encoded, so a stored value can't change which endpoint is called.
"""

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self
from urllib.parse import quote

import httpx
import jwt
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from app.core.config import Settings
from app.core.logging import get_logger
from app.services.integration_service import InstallationInfo

logger = get_logger(__name__)

# The REST API version this client is written against. With it, the workflow dispatch endpoint
# answers 200 with the new run's id and URLs (``workflow_run_id``, ``run_url``, ``html_url``).
API_VERSION = "2026-03-10"
DEFAULT_API_URL = "https://api.github.com"
# GitHub accepts App JWTs for at most 10 minutes; backdate ``iat`` for clock drift.
_JWT_LIFETIME_SECONDS = 9 * 60
_JWT_BACKDATE_SECONDS = 60
# Refresh an installation token this long before GitHub's ``expires_at`` (tokens last 1 hour).
TOKEN_REFRESH_MARGIN_SECONDS = 5 * 60
_ATTEMPTS = 3


class GitHubError(Exception):
    def __init__(self, status: int | None = None) -> None:
        self.status = status
        super().__init__(f"GitHub answered {status}" if status else "GitHub unreachable")


class GitHubTransientError(GitHubError):
    """Worth retrying: a network error, a 5xx or a rate limit."""


class GitHubAmbiguousError(GitHubTransientError):
    """A non-idempotent call (a dispatch) failed after it may have reached GitHub: a 5xx, a
    timeout while waiting for the answer, or a 2xx without the expected body. The run may
    exist, so the call must not simply be sent again.
    """


class GitHubPermanentError(GitHubError):
    """A refusal a retry won't fix (bad credentials, no access, unknown workflow, bad inputs)."""


@dataclass(frozen=True, slots=True)
class DispatchedRun:
    workflow_run_id: int
    html_url: str


@dataclass(frozen=True, slots=True)
class WorkflowRun:
    id: int
    status: str | None
    conclusion: str | None
    display_title: str
    path: str
    html_url: str

    @classmethod
    def of(cls, data: Mapping[str, Any]) -> "WorkflowRun":
        return cls(
            id=int(data["id"]),
            status=data.get("status"),
            conclusion=data.get("conclusion"),
            display_title=str(data.get("display_title", "")),
            path=str(data.get("path", "")),
            html_url=str(data.get("html_url", "")),
        )


def _segment(value: str) -> str:
    return quote(value, safe="")


def _retry_in_place(exc: BaseException) -> bool:
    # An ambiguous failure must never be sent again blindly: the job looks the run up instead.
    return isinstance(exc, GitHubTransientError) and not isinstance(exc, GitHubAmbiguousError)


def _raise_for(response: httpx.Response) -> None:
    status = response.status_code
    if status < 400:
        return
    rate_limited = status == 429 or (
        status == 403 and response.headers.get("x-ratelimit-remaining") == "0"
    )
    if rate_limited or status >= 500:
        raise GitHubTransientError(status)
    raise GitHubPermanentError(status)


class GitHubAppClient:
    def __init__(
        self,
        app_id: int,
        private_key: str,
        *,
        base_url: str = DEFAULT_API_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        retry_wait_seconds: float = 1.0,
    ) -> None:
        self._app_id = app_id
        self._private_key = private_key
        self._clock = clock
        self._retry_wait = retry_wait_seconds
        self._http = httpx.AsyncClient(
            base_url=base_url,
            transport=transport,
            timeout=httpx.Timeout(10.0, connect=5.0),
            follow_redirects=False,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "releaseguard",
            },
        )
        self._tokens: dict[int, tuple[str, float]] = {}
        self._token_lock = asyncio.Lock()

    @classmethod
    def from_settings(cls, settings: Settings) -> Self | None:
        """The configured client, or ``None`` when the GitHub App isn't set up (local dev) or
        its key file can't be read (e.g. a host path inside the compose worker container): the
        GitHub jobs then wait in ``pending`` instead of the worker crash-looping.
        """
        if settings.github_app_id is None or settings.github_app_private_key_path is None:
            return None
        try:
            private_key = Path(settings.github_app_private_key_path).read_text(encoding="utf-8")
        except OSError as exc:
            logger.error("GitHub App private key unreadable", error=type(exc).__name__)
            return None
        return cls(settings.github_app_id, private_key, base_url=settings.github_api_url)

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- authentication -----------------------------------------------------------------------

    def app_jwt(self) -> str:
        now = int(self._clock())
        claims = {
            "iat": now - _JWT_BACKDATE_SECONDS,
            "exp": now + _JWT_LIFETIME_SECONDS,
            "iss": str(self._app_id),
        }
        return jwt.encode(claims, self._private_key, algorithm="RS256")

    async def installation_token(self, installation_id: int) -> str:
        async with self._token_lock:
            cached = self._tokens.get(installation_id)
            if cached is not None and cached[1] > self._clock():
                return cached[0]
            response = await self._request(
                "POST",
                f"/app/installations/{installation_id}/access_tokens",
                bearer=self.app_jwt(),
            )
            data = response.json()
            expires_at = datetime.fromisoformat(data["expires_at"]).timestamp()
            token = str(data["token"])
            self._tokens[installation_id] = (token, expires_at - TOKEN_REFRESH_MARGIN_SECONDS)
            return token

    # --- transport ----------------------------------------------------------------------------

    async def _request(
        self,
        method: str,
        url: str,
        *,
        bearer: str,
        json: Mapping[str, Any] | None = None,
        params: Mapping[str, str | int] | None = None,
        idempotent: bool = True,
    ) -> httpx.Response:
        """One call, retried in place on transient errors.

        For a call that isn't ``idempotent`` (a dispatch), only failures that prove GitHub
        never processed the request are retried in place: a connection that never opened, a
        429 or a rate-limit 403. Anything after the request may have been processed (a 5xx, a
        read timeout, a dropped connection) raises ``GitHubAmbiguousError`` at once.
        """
        retrying = AsyncRetrying(
            stop=stop_after_attempt(_ATTEMPTS),
            wait=wait_exponential(multiplier=self._retry_wait, max=self._retry_wait * 4),
            retry=retry_if_exception(_retry_in_place),
            reraise=True,
        )
        async for attempt in retrying:
            with attempt:
                try:
                    response = await self._http.request(
                        method,
                        url,
                        json=json,
                        params=params,
                        headers={"Authorization": f"Bearer {bearer}"},
                    )
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    raise GitHubTransientError() from None  # never sent
                except httpx.TransportError:
                    if idempotent:
                        raise GitHubTransientError() from None
                    raise GitHubAmbiguousError() from None
                if not idempotent and response.status_code >= 500:
                    raise GitHubAmbiguousError(response.status_code)
                _raise_for(response)
                return response
        raise AssertionError("unreachable")  # pragma: no cover

    async def _as_installation(
        self,
        installation_id: int,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> httpx.Response:
        token = await self.installation_token(installation_id)
        return await self._request(method, url, bearer=token, **kwargs)

    # --- endpoints ----------------------------------------------------------------------------

    async def get_installation(self, installation_id: int) -> InstallationInfo | None:
        """``InstallationLookup`` for ``github.verify_installation``: ``None`` on 404 (not an
        installation of our App).
        """
        try:
            response = await self._request(
                "GET", f"/app/installations/{installation_id}", bearer=self.app_jwt()
            )
        except GitHubPermanentError as exc:
            if exc.status == 404:
                return None
            raise
        data = response.json()
        return InstallationInfo(
            account_login=str(data["account"]["login"]),
            permissions={str(k): str(v) for k, v in (data.get("permissions") or {}).items()},
        )

    async def dispatch_workflow(
        self,
        installation_id: int,
        *,
        owner: str,
        repo: str,
        workflow_file: str,
        ref: str,
        inputs: Mapping[str, str],
    ) -> DispatchedRun:
        """Start ``workflow_file`` on ``ref``. Retried in place only when the request provably
        never reached GitHub; otherwise ``GitHubAmbiguousError`` (the run may exist), and the
        job must look it up by name instead of dispatching again. A 2xx without run details (an
        older API version) is ambiguous too.
        """
        response = await self._as_installation(
            installation_id,
            "POST",
            f"/repos/{_segment(owner)}/{_segment(repo)}/actions/workflows/"
            f"{_segment(workflow_file)}/dispatches",
            json={"ref": ref, "inputs": dict(inputs)},
            idempotent=False,
        )
        try:
            data = response.json()
            return DispatchedRun(int(data["workflow_run_id"]), str(data["html_url"]))
        except (ValueError, KeyError, TypeError):
            raise GitHubAmbiguousError(response.status_code) from None

    async def get_run(
        self, installation_id: int, *, owner: str, repo: str, run_id: int
    ) -> WorkflowRun | None:
        """The run, or ``None`` when GitHub doesn't know it (404). A refused installation
        token (uninstalled or suspended App) raises instead: that's not a missing run.
        """
        token = await self.installation_token(installation_id)
        try:
            response = await self._request(
                "GET",
                f"/repos/{_segment(owner)}/{_segment(repo)}/actions/runs/{int(run_id)}",
                bearer=token,
            )
        except GitHubPermanentError as exc:
            if exc.status == 404:
                return None
            raise
        return WorkflowRun.of(response.json())

    async def find_run_by_title(
        self,
        installation_id: int,
        *,
        owner: str,
        repo: str,
        workflow_file: str,
        workflow_path: str,
        ref: str,
        title: str,
        created_after: datetime,
    ) -> WorkflowRun | None:
        """A ``workflow_dispatch`` run of ``workflow_path`` on ``ref`` named ``title`` (its
        ``run-name``), created after ``created_after``: how a retried dispatch avoids starting
        a second run. Every field must match, so a look-alike run (another workflow, branch or
        trigger) is never adopted; without a full match the job dispatches again.
        """
        response = await self._as_installation(
            installation_id,
            "GET",
            f"/repos/{_segment(owner)}/{_segment(repo)}/actions/workflows/"
            f"{_segment(workflow_file)}/runs",
            params={
                "event": "workflow_dispatch",
                "created": f">={created_after.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}",
                "per_page": 100,
            },
        )
        for run in response.json().get("workflow_runs", []):
            if (
                run.get("display_title") == title
                and run.get("event") == "workflow_dispatch"
                and run.get("head_branch") == ref
                and str(run.get("path", "")).split("@", 1)[0] == workflow_path
            ):
                return WorkflowRun.of(run)
        return None
