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
- **The setup pull request** (SCRUM-119, ADR-0008) is the only call that writes to a repository,
  with its own token scoped to that one repository (``SETUP_PR_PERMISSIONS``). It writes only
  the ``releaseguard/setup`` branch (``_write_setup_ref``) and opens a pull request from it;
  never the default branch. ``get_pull_request_state`` (SCRUM-120) only reads it, with a
  read-only token (``PULL_REQUEST_READ_PERMISSIONS``) scoped to the same repository.
- **One user token, never kept** (SCRUM-113): ``verify_user_installation`` exchanges the install
  callback's OAuth code for a user token, reads ``GET /user/installations`` with it and revokes
  it at once. The token (and its refresh token) only ever live in that call's local variables;
  the App never acts as a user otherwise.
"""

import asyncio
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self
from urllib.parse import quote, urlsplit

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
from app.models.applications import SETUP_BRANCH as SETUP_BRANCH_NAME
from app.models.enums import PullRequestState
from app.services.ai.sanitizer import SanitizedLog, redact, sanitize_log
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
# The least each call needs, requested as the installation token's ``permissions``. Only the
# setup pull request asks for ``contents``, ``workflows`` or ``pull_requests`` write, with a
# token scoped to its one repository (ADR-0008).
RUN_PERMISSIONS: Mapping[str, str] = {"actions": "write", "metadata": "read"}
READ_REPOSITORIES_PERMISSIONS: Mapping[str, str] = {"metadata": "read"}
# Reading the setup pull request's state (SCRUM-120): read-only, one repository.
PULL_REQUEST_READ_PERMISSIONS: Mapping[str, str] = {"pull_requests": "read", "metadata": "read"}
# Reading a failed run's job log for the AI analysis (SCRUM-80): read-only, one repository.
LOG_READ_PERMISSIONS: Mapping[str, str] = {"actions": "read", "metadata": "read"}
# The log is read through a rolling tail of this many bytes, and the download stops at the cap.
MAX_JOB_LOG_BYTES = 2_000_000
MAX_JOB_LOG_DOWNLOAD_BYTES = 16 * 1024 * 1024
_MAX_JOB_NAME_CHARS = 100
_FAILED_JOB_CONCLUSIONS = ("failure", "timed_out")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
SETUP_PR_PERMISSIONS: Mapping[str, str] = {
    "contents": "write",
    "pull_requests": "write",
    "workflows": "write",
    "metadata": "read",
}
# The only branch the setup pull request writes (``app.models.applications.SETUP_BRANCH``).
SETUP_BRANCH = SETUP_BRANCH_NAME
_SETUP_REF = f"refs/heads/{SETUP_BRANCH}"


class GitHubError(Exception):
    def __init__(self, status: int | None = None, *, repository_inaccessible: bool = False) -> None:
        self.status = status
        # A 422 whose message says a requested repository isn't accessible to the installation
        # (a token mint with ``repository_ids``). Only this flag is kept, never the message.
        self.repository_inaccessible = repository_inaccessible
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


class GitHubNeedsPermissionError(GitHubPermanentError):
    """The installation lacks a permission the call needs: the token mint was refused (422/403),
    or a write answered 403 (not a rate limit). An Admin must accept the App's permissions.
    """


class SetupBranchRefusedError(GitHubPermanentError):
    """The setup branch would be the repository's default branch: nothing is written."""


class GitHubRepositoryNotInInstallationError(GitHubPermanentError):
    """The repository isn't one the installation can reach (the token mint refused its id), or
    the repository behind the id now belongs to another owner: nothing is written.
    """


@dataclass(frozen=True, slots=True)
class SetupFile:
    path: str
    content: str


@dataclass(frozen=True, slots=True)
class OpenedPullRequest:
    number: int
    url: str
    base: str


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
class FailedJobLog:
    """The first failed job of a run, its name redacted and its log already through the
    sanitizer. The raw log text is never part of this object.
    """

    job_name: str
    logs: SanitizedLog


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


type _TokenKey = tuple[int, frozenset[tuple[str, str]], tuple[int, ...] | None]


def _token_key(
    installation_id: int,
    permissions: Mapping[str, str],
    repository_ids: Sequence[int] | None = None,
) -> _TokenKey:
    repositories = tuple(sorted(repository_ids)) if repository_ids is not None else None
    return (installation_id, frozenset(permissions.items()), repositories)


def _segment(value: str) -> str:
    return quote(value, safe="")


def _retry_in_place(exc: BaseException) -> bool:
    # An ambiguous failure must never be sent again blindly: the job looks the run up instead.
    return isinstance(exc, GitHubTransientError) and not isinstance(exc, GitHubAmbiguousError)


_INACCESSIBLE_REPOSITORY = re.compile(r"repositor(?:y|ies)\b.*\bnot accessible", re.IGNORECASE)


def _repository_inaccessible(response: httpx.Response) -> bool:
    """Whether a 422's JSON ``message`` says a repository isn't accessible. The message is
    matched only, never logged, stored or put in the error.
    """
    try:
        message = response.json().get("message")
    except (ValueError, AttributeError):
        return False
    return isinstance(message, str) and bool(_INACCESSIBLE_REPOSITORY.search(message[:500]))


def _raise_for(response: httpx.Response) -> None:
    status = response.status_code
    if status < 400:
        return
    # Primary rate limit (no requests left) or secondary rate limit (``retry-after``).
    rate_limited = status == 429 or (
        status == 403
        and (
            response.headers.get("x-ratelimit-remaining") == "0"
            or "retry-after" in response.headers
        )
    )
    if rate_limited or status >= 500:
        raise GitHubTransientError(status)
    raise GitHubPermanentError(
        status, repository_inaccessible=status == 422 and _repository_inaccessible(response)
    )


_APP_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,32}[a-z0-9])?$")
_APP_CLIENT_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


@dataclass(frozen=True)
class AppCredentials:
    """What GitHub returns when a manifest code is converted (SCRUM-143). The secrets are kept
    out of ``repr`` so a log line or traceback can't print them.
    """

    id: int
    slug: str
    client_id: str
    client_secret: str = field(repr=False)
    webhook_secret: str | None = field(repr=False)
    pem: str = field(repr=False)


def _parse_app_credentials(body: object) -> AppCredentials:
    """The converted App, or ``GitHubPermanentError`` (status 200: GitHub answered, but not
    with an App we can use). Nothing from the body is put in the error.
    """
    if not isinstance(body, dict):
        raise GitHubPermanentError(200)
    app_id = body.get("id")
    slug = body.get("slug")
    client_id = body.get("client_id")
    client_secret = body.get("client_secret")
    webhook_secret = body.get("webhook_secret")
    pem = body.get("pem")
    if (
        not isinstance(app_id, int)
        or isinstance(app_id, bool)
        or app_id < 1
        or not isinstance(slug, str)
        or _APP_SLUG.fullmatch(slug) is None
        or not isinstance(client_id, str)
        or _APP_CLIENT_ID.fullmatch(client_id) is None
        or not isinstance(client_secret, str)
        or not client_secret.strip()
        or not (webhook_secret is None or (isinstance(webhook_secret, str) and webhook_secret))
        or not isinstance(pem, str)
        or not pem.lstrip().startswith("-----BEGIN")
    ):
        raise GitHubPermanentError(200)
    return AppCredentials(
        id=app_id,
        slug=slug,
        client_id=client_id,
        client_secret=client_secret,
        webhook_secret=webhook_secret,
        pem=pem,
    )


async def convert_app_manifest(
    code: str,
    *,
    base_url: str = DEFAULT_API_URL,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AppCredentials:
    """``POST /app-manifests/{code}/conversions``: trade the single-use manifest code for the
    new App's credentials. The only GitHub call that carries no authentication (the code is the
    credential), so it is its own function and never goes through ``GitHubAppClient``. Not
    retried here: a retry after a lost answer would meet a spent code, and the job's own backoff
    handles a transient failure. A 404/422 means the code is unknown, spent or expired.
    """
    try:
        async with httpx.AsyncClient(
            base_url=base_url,
            transport=transport,
            timeout=httpx.Timeout(10.0, connect=5.0),
            follow_redirects=False,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "releaseguard",
            },
        ) as http:
            response = await http.post(f"/app-manifests/{_segment(code)}/conversions")
    except httpx.HTTPError:
        raise GitHubTransientError(None) from None
    _raise_for(response)
    try:
        body = response.json()
    except ValueError:
        raise GitHubPermanentError(response.status_code) from None
    return _parse_app_credentials(body)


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
        if settings.github_app_id is None:
            return None
        if settings.github_app_private_key_path is not None:
            try:
                private_key = Path(settings.github_app_private_key_path).read_text(encoding="utf-8")
            except OSError as exc:
                logger.error("GitHub App private key unreadable", error=type(exc).__name__)
                return None
        elif settings.github_app_private_key is not None:
            private_key = settings.github_app_private_key.get_secret_value()
        else:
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

    async def ping(self) -> str | None:
        """One ``GET /app`` with the App JWT (SCRUM-131): ``None`` when GitHub answers and
        accepts the App's key, else a reason code, never text: ``http_<status>``, ``timeout``
        or ``network``. A single attempt with no retry, since the answer is the measurement; the
        caller bounds the whole call. Needs no installation and no permission.
        """
        try:
            response = await self._http.request(
                "GET", "/app", headers={"Authorization": f"Bearer {self.app_jwt()}"}
            )
        except httpx.TimeoutException:
            return "timeout"
        except httpx.HTTPError:
            return "network"
        if response.status_code >= 400:
            return f"http_{response.status_code}"
        return None

    # --- authentication -----------------------------------------------------------------------

    def app_jwt(self) -> str:
        now = int(self._clock())
        claims = {
            "iat": now - _JWT_BACKDATE_SECONDS,
            "exp": now + _JWT_LIFETIME_SECONDS,
            "iss": str(self._app_id),
        }
        return jwt.encode(claims, self._private_key, algorithm="RS256")

    async def installation_token(
        self,
        installation_id: int,
        permissions: Mapping[str, str],
        *,
        repository_ids: Sequence[int] | None = None,
    ) -> str:
        """An installation token limited to ``permissions`` (``POST
        /app/installations/{id}/access_tokens`` with a ``permissions`` object) and, when given,
        to ``repository_ids``, cached per installation, permission set and repository set until
        shortly before it expires. ``permissions`` is required and must not be empty, so no call
        can mint a token with everything the installation was granted.
        """
        if not permissions:
            raise ValueError("an installation token needs an explicit permission set")
        if repository_ids is not None and not repository_ids:
            raise ValueError("an empty repository set would mean every repository")
        key = _token_key(installation_id, permissions, repository_ids)
        body: dict[str, Any] = {"permissions": dict(permissions)}
        if repository_ids is not None:
            body["repository_ids"] = [int(r) for r in sorted(repository_ids)]
        async with self._token_lock:
            cached = self._tokens.get(key)
            if cached is not None and cached[1] > self._clock():
                return cached[0]
            response = await self._request(
                "POST",
                f"/app/installations/{installation_id}/access_tokens",
                bearer=self.app_jwt(),
                json=body,
            )
            data = response.json()
            expires_at = datetime.fromisoformat(data["expires_at"]).timestamp()
            token = str(data["token"])
            self._tokens[key] = (token, expires_at - TOKEN_REFRESH_MARGIN_SECONDS)
            return token

    def _evict_token(
        self,
        installation_id: int,
        permissions: Mapping[str, str],
        repository_ids: Sequence[int] | None = None,
    ) -> None:
        self._tokens.pop(_token_key(installation_id, permissions, repository_ids), None)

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

    # --- failed job logs (SCRUM-80) -----------------------------------------------------------

    async def fetch_failed_job_log(
        self,
        installation_id: int,
        *,
        repository_id: int,
        run_id: int,
    ) -> FailedJobLog | None:
        """The sanitized log of the first failed job of run ``run_id``, or ``None`` when GitHub
        has none to give (unknown run, no failed job, logs missing or expired): never an error,
        so the analysis is stored as unavailable and nothing retries.

        Read-only: the token carries ``LOG_READ_PERMISSIONS`` and is scoped to
        ``repository_id``; the repository is addressed by id, so a rename doesn't break it.
        ``GET .../logs`` answers 302 with a signed URL that is fetched with **no** bearer, so the
        token never reaches the blob host. Only the tail of the log is kept
        (``MAX_JOB_LOG_BYTES``); a log past ``MAX_JOB_LOG_DOWNLOAD_BYTES`` is unavailable (its
        end, where the failure is, was never read). The raw text is a local that goes straight
        into ``sanitize_log`` and is never returned, stored, logged or put in an exception. The
        signed URL (its ``sig`` is a credential) is never logged either. A 5xx or a network error
        is a ``GitHubTransientError`` (the job runner bounds the retries); a malformed answer, a
        body that doesn't decode, a redirect from the blob host or a non-https link is a
        ``GitHubPermanentError``.
        """
        repository_ids = (int(repository_id),)
        token = await self.installation_token(
            installation_id, LOG_READ_PERMISSIONS, repository_ids=repository_ids
        )
        base = f"/repositories/{int(repository_id)}/actions"
        try:
            job = await self._first_failed_job(base, int(run_id), token)
            if job is None:
                return None
            job_id, job_name = job
            location = await self._job_log_location(base, job_id, token)
        except GitHubPermanentError as exc:
            if exc.status == 401:
                self._evict_token(installation_id, LOG_READ_PERMISSIONS, repository_ids)
            raise
        if location is None:
            return None
        raw = await self._download_log_tail(location)
        if raw is None or not raw.strip():
            return None
        # Up to 2 MB of regex work: off the worker's event loop.
        logs = await asyncio.to_thread(sanitize_log, raw)
        return FailedJobLog(job_name=job_name, logs=logs)

    async def _first_failed_job(self, base: str, run_id: int, token: str) -> tuple[int, str] | None:
        try:
            response = await self._request(
                "GET",
                f"{base}/runs/{run_id}/jobs",
                bearer=token,
                params={"filter": "latest", "per_page": 100},
            )
        except GitHubPermanentError as exc:
            if exc.status == 404:
                return None
            raise
        try:
            for job in response.json()["jobs"]:
                if job["conclusion"] in _FAILED_JOB_CONCLUSIONS:
                    # The name is workflow text (matrix values): redacted like the log.
                    name = _CONTROL_CHARS.sub(" ", redact(str(job["name"])))
                    return int(job["id"]), name[:_MAX_JOB_NAME_CHARS]
        except (ValueError, KeyError, TypeError):
            raise GitHubPermanentError() from None
        return None

    async def _job_log_location(self, base: str, job_id: int, token: str) -> str | None:
        try:
            response = await self._request("GET", f"{base}/jobs/{job_id}/logs", bearer=token)
        except GitHubPermanentError as exc:
            if exc.status in (404, 410):
                return None
            raise
        location: str | None = response.headers.get("location")
        if response.status_code != 302 or not location:
            raise GitHubPermanentError(response.status_code)
        parts = urlsplit(location)
        if parts.scheme != "https" or not parts.hostname:
            raise GitHubPermanentError()
        return location

    async def _download_log_tail(self, url: str) -> str | None:
        """The log's last ``MAX_JOB_LOG_BYTES`` bytes as text, cut at a line boundary (the cut
        may have split a secret), or ``None`` when the link is gone or the log is longer than
        ``MAX_JOB_LOG_DOWNLOAD_BYTES`` (a middle slice would hide the failure). No
        ``Authorization`` header and no redirect is followed. An exception never carries the
        signed URL.
        """
        tail = bytearray()
        total = 0
        dropped_front = False
        try:
            async with self._http.stream("GET", url) as response:
                status = response.status_code
                if status in (403, 404, 410):
                    return None
                if status != 200:
                    if status == 429 or status >= 500:
                        raise GitHubTransientError(status)
                    raise GitHubPermanentError(status)
                async for chunk in response.aiter_bytes(65536):
                    total += len(chunk)
                    tail += chunk
                    if len(tail) > MAX_JOB_LOG_BYTES:
                        del tail[: len(tail) - MAX_JOB_LOG_BYTES]
                        dropped_front = True
                    if total > MAX_JOB_LOG_DOWNLOAD_BYTES:
                        return None
        except httpx.TransportError:
            raise GitHubTransientError() from None
        except (httpx.HTTPError, httpx.InvalidURL):
            # A body that doesn't decode (bad gzip) or a URL httpx refuses: not worth a retry.
            raise GitHubPermanentError() from None
        if dropped_front:
            newline = tail.find(b"\n")
            del tail[: newline + 1 if newline >= 0 else len(tail)]
        return tail.decode("utf-8", errors="replace")

    # --- setup pull request (SCRUM-119, ADR-0008) --------------------------------------------

    async def get_pull_request_state(
        self,
        installation_id: int,
        *,
        repository_id: int,
        number: int,
    ) -> PullRequestState:
        """Whether pull request ``number`` is open, closed or merged (``GET
        /repositories/{repository_id}/pulls/{number}``, by id: a rename doesn't matter).
        Read-only: the token carries
        ``PULL_REQUEST_READ_PERMISSIONS`` and is scoped to ``repository_id``, so a repository
        the installation can't reach (or another one) is refused. A refusal (401/403/404) is a
        ``GitHubPermanentError``; a malformed answer too.
        """
        repository_ids = (int(repository_id),)
        token = await self.installation_token(
            installation_id, PULL_REQUEST_READ_PERMISSIONS, repository_ids=repository_ids
        )
        try:
            response = await self._request(
                "GET",
                f"/repositories/{repository_ids[0]}/pulls/{int(number)}",
                bearer=token,
            )
        except GitHubPermanentError as exc:
            if exc.status == 401:
                self._evict_token(installation_id, PULL_REQUEST_READ_PERMISSIONS, repository_ids)
            raise
        try:
            data = response.json()
            if data["merged"] is True:
                return PullRequestState.MERGED
            state = data["state"]
        except (ValueError, KeyError, TypeError):
            raise GitHubPermanentError() from None
        if state == "open":
            return PullRequestState.OPEN
        if state == "closed":
            return PullRequestState.CLOSED
        raise GitHubPermanentError()

    async def open_setup_pull_request(
        self,
        installation_id: int,
        *,
        repository_id: int,
        owner: str,
        files: Sequence[SetupFile],
        commit_message: str,
        title: str,
        body: str,
    ) -> OpenedPullRequest:
        """Commit ``files`` on top of the default branch to ``releaseguard/setup`` (created, or
        force-updated: commits pushed there are replaced) and open, or update, the one pull
        request from it into the default branch.

        One token, scoped to ``repository_id`` with ``SETUP_PR_PERMISSIONS``. The repository is
        read **by id** first; its current name is used from then on (a rename doesn't break the
        setup), its owner must still be ``owner`` (``GitHubRepositoryNotInInstallationError``),
        and a default branch named like the setup branch is refused
        (``SetupBranchRefusedError``), all **before anything is written**. The only ref written
        is ``refs/heads/releaseguard/setup`` (``_write_setup_ref``); the default branch is only
        read. A token mint refused for the repository is
        ``GitHubRepositoryNotInInstallationError``; for permissions (403/422), or a 403 on a call
        that isn't a rate limit, ``GitHubNeedsPermissionError``.
        """
        if not files:
            raise ValueError("a setup pull request needs files")
        repository_ids = (int(repository_id),)
        try:
            token = await self.installation_token(
                installation_id, SETUP_PR_PERMISSIONS, repository_ids=repository_ids
            )
        except GitHubPermanentError as exc:
            if exc.status == 422 and exc.repository_inaccessible:
                raise GitHubRepositoryNotInInstallationError(422) from None
            if exc.status in (403, 422):
                raise GitHubNeedsPermissionError(exc.status) from None
            raise

        async def call(method: str, url: str, **kwargs: Any) -> httpx.Response:
            try:
                return await self._request(method, url, bearer=token, **kwargs)
            except GitHubPermanentError as exc:
                if exc.status == 401:
                    self._evict_token(installation_id, SETUP_PR_PERMISSIONS, repository_ids)
                if exc.status == 403:  # a rate limit is transient, so never lands here
                    raise GitHubNeedsPermissionError(403) from None
                raise

        try:
            repository = (await call("GET", f"/repositories/{int(repository_id)}")).json()
            current_owner = repository["owner"]["login"]
            current_name = repository["name"]
            default_branch = repository["default_branch"]
            if int(repository["id"]) != int(repository_id) or not all(
                isinstance(value, str) and value
                for value in (current_owner, current_name, default_branch)
            ):
                raise GitHubPermanentError()
            if current_owner.casefold() != owner.casefold():
                raise GitHubRepositoryNotInInstallationError()  # transferred to another owner
            if default_branch.casefold() == SETUP_BRANCH.casefold():
                raise SetupBranchRefusedError()
            base = f"/repos/{_segment(current_owner)}/{_segment(current_name)}"

            async def repo_call(method: str, url: str, **kwargs: Any) -> httpx.Response:
                return await call(method, f"{base}{url}", **kwargs)

            branch_path = quote(default_branch, safe="/")
            head = (await repo_call("GET", f"/git/ref/heads/{branch_path}")).json()
            base_sha = str(head["object"]["sha"])
            base_tree = str(
                (await repo_call("GET", f"/git/commits/{_segment(base_sha)}")).json()["tree"]["sha"]
            )
            tree = (
                await repo_call(
                    "POST",
                    "/git/trees",
                    json={
                        "base_tree": base_tree,
                        "tree": [
                            {"path": f.path, "mode": "100644", "type": "blob", "content": f.content}
                            for f in files
                        ],
                    },
                )
            ).json()
            commit = (
                await repo_call(
                    "POST",
                    "/git/commits",
                    json={"message": commit_message, "tree": tree["sha"], "parents": [base_sha]},
                )
            ).json()
            await self._write_setup_ref(repo_call, str(commit["sha"]), default_branch)
            return await self._open_or_update_pull(
                repo_call, current_owner, default_branch, title, body
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            raise GitHubPermanentError() from None

    async def _write_setup_ref(
        self, call: Callable[..., Any], commit_sha: str, default_branch: str
    ) -> None:
        """Point ``refs/heads/releaseguard/setup`` at ``commit_sha`` (create, or force-update).
        The one place this client writes a ref, and it can only ever write that ref.
        """
        ref = _SETUP_REF
        if ref != "refs/heads/releaseguard/setup" or SETUP_BRANCH.casefold() == (
            default_branch.casefold()
        ):
            raise SetupBranchRefusedError()
        try:
            await call("GET", f"/git/ref/heads/{SETUP_BRANCH}")
        except GitHubPermanentError as exc:
            if exc.status != 404:
                raise
            await call("POST", "/git/refs", json={"ref": ref, "sha": commit_sha})
            return
        await call(
            "PATCH", f"/git/refs/heads/{SETUP_BRANCH}", json={"sha": commit_sha, "force": True}
        )

    async def _open_or_update_pull(
        self, call: Callable[..., Any], owner: str, base_branch: str, title: str, body: str
    ) -> OpenedPullRequest:
        """The open pull request from the setup branch, whatever its base (the default branch
        may have been renamed since it was opened), is updated and retargeted at the current
        default branch; without one, a new one is opened.
        """

        async def find_open() -> Mapping[str, Any] | None:
            pulls = (
                await call(
                    "GET",
                    "/pulls",
                    params={"head": f"{owner}:{SETUP_BRANCH}", "state": "open"},
                )
            ).json()
            return dict(pulls[0]) if pulls else None

        existing = await find_open()
        if existing is None:
            try:
                created = (
                    await call(
                        "POST",
                        "/pulls",
                        json={
                            "title": title,
                            "head": SETUP_BRANCH,
                            "base": base_branch,
                            "body": body,
                        },
                    )
                ).json()
                return OpenedPullRequest(
                    int(created["number"]), str(created["html_url"]), base_branch
                )
            except GitHubPermanentError as exc:
                if exc.status != 422:  # 422: one exists already (opened meanwhile)
                    raise
                existing = await find_open()
                if existing is None:
                    raise
        number = int(existing["number"])
        updated = (
            await call(
                "PATCH",
                f"/pulls/{number}",
                json={"title": title, "body": body, "base": base_branch},
            )
        ).json()
        return OpenedPullRequest(number, str(updated["html_url"]), base_branch)
