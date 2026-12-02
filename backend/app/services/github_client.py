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
- **One user token, never kept** (SCRUM-113): ``verify_user_installation`` exchanges the install
  callback's OAuth code for a user token, reads ``GET /user/installations`` with it and revokes
  it at once. The token (and its refresh token) only ever live in that call's local variables;
  the App never acts as a user otherwise.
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
from app.services.integration_service import InstallationInfo, VerificationRefused

logger = get_logger(__name__)

# The REST API version this client is written against. With it, the workflow dispatch endpoint
# answers 200 with the new run's id and URLs (``workflow_run_id``, ``run_url``, ``html_url``).
API_VERSION = "2026-03-10"
DEFAULT_API_URL = "https://api.github.com"
DEFAULT_WEB_URL = "https://github.com"
# /user/installations pages read while looking for the installation (100 per page).
_MAX_INSTALLATION_PAGES = 10
# /installation/repositories pages read by a sync (100 per page: 5000 repositories).
_MAX_REPOSITORY_PAGES = 50
# GitHub accepts App JWTs for at most 10 minutes; backdate ``iat`` for clock drift.
_JWT_LIFETIME_SECONDS = 9 * 60
_JWT_BACKDATE_SECONDS = 60
# Refresh an installation token this long before GitHub's ``expires_at`` (tokens last 1 hour).
TOKEN_REFRESH_MARGIN_SECONDS = 5 * 60
_ATTEMPTS = 3
# The least each call needs, requested as the installation token's ``permissions``: nothing in
# this client asks for ``contents``, ``workflows`` or ``pull_requests`` write (ADR-0008: the setup
# pull request job mints its own scoped token).
RUN_PERMISSIONS: Mapping[str, str] = {"actions": "write", "metadata": "read"}
READ_REPOSITORIES_PERMISSIONS: Mapping[str, str] = {"metadata": "read"}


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


@dataclass(frozen=True, slots=True)
class InstallationRepositoryInfo:
    """One repository of ``GET /installation/repositories``."""

    github_repository_id: int
    owner: str
    name: str
    default_branch: str
    private: bool
    archived: bool

    @classmethod
    def of(cls, data: Mapping[str, Any]) -> "InstallationRepositoryInfo":
        """A listing item. Every field is required: a missing or mistyped one raises (the
        caller turns that into ``GitHubPermanentError``), never a guessed default.
        """
        owner, name, branch = data["owner"]["login"], data["name"], data["default_branch"]
        private, archived = data["private"], data["archived"]
        if not (
            all(isinstance(value, str) and value for value in (owner, name, branch))
            and isinstance(private, bool)
            and isinstance(archived, bool)
        ):
            raise ValueError("malformed repository")
        return cls(
            github_repository_id=int(data["id"]),
            owner=owner,
            name=name,
            default_branch=branch,
            private=private,
            archived=archived,
        )


type _TokenKey = tuple[int, frozenset[tuple[str, str]]]


def _token_key(installation_id: int, permissions: Mapping[str, str]) -> _TokenKey:
    return (installation_id, frozenset(permissions.items()))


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
        client_id: str | None = None,
        client_secret: str | None = None,
        web_url: str = DEFAULT_WEB_URL,
    ) -> None:
        self._app_id = app_id
        self._private_key = private_key
        self._client_id = client_id
        self._client_secret = client_secret
        self._web_url = web_url.rstrip("/")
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
        # One token per (installation, permission set): each call asks for the least it needs.
        self._tokens: dict[_TokenKey, tuple[str, float]] = {}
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
        secret = settings.github_app_client_secret
        return cls(
            settings.github_app_id,
            private_key,
            base_url=settings.github_api_url,
            client_id=settings.github_app_client_id,
            client_secret=secret.get_secret_value() if secret is not None else None,
            web_url=settings.github_web_url,
        )

    @property
    def can_verify_users(self) -> bool:
        """Whether the OAuth client is configured, so installation checks can run."""
        return bool(self._client_id and self._client_secret)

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

    async def installation_token(self, installation_id: int, permissions: Mapping[str, str]) -> str:
        """An installation token limited to ``permissions`` (``POST
        /app/installations/{id}/access_tokens`` with a ``permissions`` object), cached per
        installation and permission set until shortly before it expires. ``permissions`` is
        required and must not be empty, so no call can mint a token with everything the
        installation was granted.
        """
        if not permissions:
            raise ValueError("an installation token needs an explicit permission set")
        key = _token_key(installation_id, permissions)
        async with self._token_lock:
            cached = self._tokens.get(key)
            if cached is not None and cached[1] > self._clock():
                return cached[0]
            response = await self._request(
                "POST",
                f"/app/installations/{installation_id}/access_tokens",
                bearer=self.app_jwt(),
                json={"permissions": dict(permissions)},
            )
            data = response.json()
            expires_at = datetime.fromisoformat(data["expires_at"]).timestamp()
            token = str(data["token"])
            self._tokens[key] = (token, expires_at - TOKEN_REFRESH_MARGIN_SECONDS)
            return token

    def _evict_token(self, installation_id: int, permissions: Mapping[str, str]) -> None:
        self._tokens.pop(_token_key(installation_id, permissions), None)

    # --- transport ----------------------------------------------------------------------------

    async def _request(
        self,
        method: str,
        url: str,
        *,
        bearer: str | None,
        json: Mapping[str, Any] | None = None,
        params: Mapping[str, str | int] | None = None,
        idempotent: bool = True,
        headers: Mapping[str, str] | None = None,
        auth: httpx.Auth | None = None,
    ) -> httpx.Response:
        """One call, retried in place on transient errors.

        For a call that isn't ``idempotent`` (a dispatch), only failures that prove GitHub
        never processed the request are retried in place: a connection that never opened, a
        429 or a rate-limit 403. Anything after the request may have been processed (a 5xx, a
        read timeout, a dropped connection) raises ``GitHubAmbiguousError`` at once.

        ``bearer=None`` sends no bearer token (``auth`` or the request body authenticates it).
        """
        request_headers = dict(headers or {})
        if bearer is not None:
            request_headers["Authorization"] = f"Bearer {bearer}"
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
                        headers=request_headers,
                        auth=auth if auth is not None else httpx.USE_CLIENT_DEFAULT,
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
        permissions: Mapping[str, str],
        method: str,
        url: str,
        **kwargs: Any,
    ) -> httpx.Response:
        token = await self.installation_token(installation_id, permissions)
        return await self._request(method, url, bearer=token, **kwargs)

    # --- endpoints ----------------------------------------------------------------------------

    async def verify_user_installation(
        self, code: str, installation_id: int
    ) -> InstallationInfo | VerificationRefused:
        """``InstallationLookup`` for ``github.verify_installation``: whether the user who
        installed (the install callback's OAuth ``code``) controls ``installation_id``.

        Exchanges the code for a user token, then requires:

        1. the installation in that user's ``GET /user/installations`` (only our App's
           installations are listed, but any read access to one covered repository is enough to
           be listed there, so this alone doesn't prove control);
        2. for a personal account, that account being the user (``GET /user``);
        3. for an organization, the user being an admin of **every** repository it covers:
           ``GET /user/installations/{id}/repositories`` shows admin on each, and lists as many
           as the installation covers (``GET /installation/repositories``, one installation
           token, read only).

        The token is revoked whatever happens. The account and permissions come from the listed
        entry. Raises a
        ``GitHubTransientError`` when GitHub can't answer, so the job is retried (a code is single
        use: once it has been exchanged, nothing is raised for a retry, which could only fail;
        GitHub failing after the exchange is ``GITHUB_UNREACHABLE``).
        """
        if not self.can_verify_users:
            raise RuntimeError("GitHub App OAuth client not configured")
        token = await self._exchange_code(code)
        if token is None:
            return VerificationRefused.CODE_EXCHANGE_FAILED
        result: InstallationInfo | VerificationRefused
        try:
            result = await self._check_user_installation(token, installation_id)
        except (GitHubError, ValueError, KeyError, TypeError, AttributeError) as exc:
            # The code is spent: a retried job would only fail its exchange.
            logger.warning("GitHub user installations unavailable", error=type(exc).__name__)
            result = VerificationRefused.GITHUB_UNREACHABLE
        finally:
            await self._revoke_user_token(token)
        if isinstance(result, VerificationRefused):
            # An installation token read the repository count: don't keep it for one we refused.
            self._evict_token(installation_id, READ_REPOSITORIES_PERMISSIONS)
        return result

    async def _exchange_code(self, code: str) -> str | None:
        """The user access token for ``code``, or ``None`` when GitHub refuses the code (bad,
        expired or already used) or the client credentials. Single use, so never retried after
        it may have reached GitHub (``idempotent=False``).
        """
        try:
            response = await self._request(
                "POST",
                f"{self._web_url}/login/oauth/access_token",
                bearer=None,
                json={
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "code": code,
                },
                headers={"Accept": "application/json"},
                idempotent=False,
            )
        except GitHubPermanentError as exc:
            logger.warning("GitHub refused the OAuth code exchange", status=exc.status)
            return None
        try:
            data = response.json()
        except ValueError:
            data = None  # GitHub answered, so the code may be spent: don't retry it
        token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            # GitHub answers 200 with {"error": "bad_verification_code", ...}: log the code
            # name only (it's GitHub's error id, never a credential).
            error = data.get("error") if isinstance(data, dict) else None
            logger.warning(
                "GitHub refused the OAuth code exchange",
                oauth_error=str(error)[:64] if error else "no_access_token",
            )
            return None
        return token

    async def _check_user_installation(
        self, token: str, installation_id: int
    ) -> InstallationInfo | VerificationRefused:
        item = await self._find_user_installation(token, installation_id)
        if item is None:
            return VerificationRefused.NOT_IN_USER_INSTALLATIONS
        account = item["account"]
        if account.get("type") == "User":
            user = (await self._request("GET", "/user", bearer=token)).json()
            if int(user["id"]) != int(account["id"]):
                return VerificationRefused.NOT_INSTALLATION_ADMIN
        elif not await self._administers_every_repository(token, installation_id):
            return VerificationRefused.NOT_INSTALLATION_ADMIN
        return InstallationInfo(
            account_login=str(account["login"]),
            permissions={str(k): str(v) for k, v in (item.get("permissions") or {}).items()},
        )

    async def _administers_every_repository(self, token: str, installation_id: int) -> bool:
        seen = 0
        for page in range(1, _MAX_INSTALLATION_PAGES + 1):
            response = await self._request(
                "GET",
                f"/user/installations/{int(installation_id)}/repositories",
                bearer=token,
                params={"per_page": 100, "page": page},
            )
            data = response.json()
            repositories = data["repositories"]
            for repository in repositories:
                if (repository.get("permissions") or {}).get("admin") is not True:
                    return False
            seen += len(repositories)
            if len(repositories) < 100 or seen >= int(data["total_count"]):
                break
        else:
            return False  # more than we check: refuse rather than guess
        covered = await self._as_installation(
            installation_id,
            READ_REPOSITORIES_PERMISSIONS,
            "GET",
            "/installation/repositories",
            params={"per_page": 1},
        )
        return seen > 0 and seen == int(covered.json()["total_count"])

    async def _find_user_installation(
        self, token: str, installation_id: int
    ) -> Mapping[str, Any] | None:
        for page in range(1, _MAX_INSTALLATION_PAGES + 1):
            try:
                response = await self._request(
                    "GET",
                    "/user/installations",
                    bearer=token,
                    params={"per_page": 100, "page": page},
                )
            except GitHubPermanentError as exc:
                logger.warning("GitHub refused the user's installation list", status=exc.status)
                return None
            data = response.json()
            installations = data.get("installations") or []
            for item in installations:
                if item.get("id") == installation_id:
                    return dict(item)
            if len(installations) < 100 or page * 100 >= int(data.get("total_count") or 0):
                break
        return None

    async def _revoke_user_token(self, token: str) -> None:
        """Best effort: the token isn't stored anywhere, and it expires by itself (8 h)."""
        if self._client_id is None or self._client_secret is None:
            return
        try:
            await self._request(
                "DELETE",
                f"/applications/{_segment(self._client_id)}/token",
                bearer=None,
                json={"access_token": token},
                auth=httpx.BasicAuth(self._client_id, self._client_secret),
            )
        except GitHubError as exc:
            logger.warning("Couldn't revoke the GitHub user token", error=type(exc).__name__)

    async def list_installation_repositories(
        self, installation_id: int
    ) -> list[InstallationRepositoryInfo]:
        """Every repository the installation can access (``GET /installation/repositories``,
        100 per page, all pages), with a ``metadata: read`` token only.

        Never a partial set, because the caller replaces its stored list with the result:

        - past ``_MAX_REPOSITORY_PAGES`` pages, or on a malformed item or page:
          ``GitHubPermanentError``;
        - when the listing shifted while we paged (a short page before ``total_count`` was
          reached, more repositories than ``total_count``, or one id twice):
          ``GitHubTransientError``, so the job retries against a settled listing.

        A 401 (the cached token was revoked) drops that cached token.
        """
        found: dict[int, InstallationRepositoryInfo] = {}
        for page in range(1, _MAX_REPOSITORY_PAGES + 1):
            try:
                response = await self._as_installation(
                    installation_id,
                    READ_REPOSITORIES_PERMISSIONS,
                    "GET",
                    "/installation/repositories",
                    params={"per_page": 100, "page": page},
                )
            except GitHubPermanentError as exc:
                if exc.status == 401:
                    self._evict_token(installation_id, READ_REPOSITORIES_PERMISSIONS)
                raise
            try:
                data = response.json()
                repositories = data["repositories"]
                total = int(data["total_count"])
                infos = [InstallationRepositoryInfo.of(item) for item in repositories]
            except (ValueError, KeyError, TypeError, AttributeError):
                raise GitHubPermanentError(response.status_code) from None
            for info in infos:
                if info.github_repository_id in found:
                    raise GitHubTransientError()  # the listing shifted under us
                found[info.github_repository_id] = info
            if len(found) > total:
                raise GitHubTransientError()
            if len(repositories) < 100 or len(found) == total:
                if len(found) != total:
                    raise GitHubTransientError()  # a short page before the end: it shifted
                return list(found.values())
        raise GitHubPermanentError()  # more than we sync: refuse rather than return part of it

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
            RUN_PERMISSIONS,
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
        token = await self.installation_token(installation_id, RUN_PERMISSIONS)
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
            RUN_PERMISSIONS,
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
