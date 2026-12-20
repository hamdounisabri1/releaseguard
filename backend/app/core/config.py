"""Typed application settings, loaded from environment variables (and the repo-root ``.env``).

A missing or invalid required setting raises ``pydantic.ValidationError`` when ``Settings()`` is
built, which happens when ``app.main`` is imported, so the API refuses to start.
"""

import base64
import binascii
import ipaddress
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.core.security import normalize_origin

# backend/app/core/config.py -> parents[3] is the repository root. Ignored if the file is absent
# (containers, CI), where the environment is the only source.
REPO_ROOT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"
# The ai_analysis job shares one lease between the failed job's log fetch and the model call:
# the fetch gets at least this long, and both end this long before the runner's 90% cut-off.
AI_LOG_FETCH_MIN_SECONDS = 5.0
AI_LEASE_MARGIN_SECONDS = 5.0

Environment = Literal["local", "ci", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


def _parse_origin(value: str) -> str:
    origin = normalize_origin(value)
    if origin is None:
        raise ValueError(
            "not a bare origin; use scheme://host[:port] with http or https "
            "and no path, query or credentials"
        )
    return origin


def decode_encryption_key(value: str) -> bytes:
    """A base64 (standard or URL-safe) string of exactly 32 bytes. The message never echoes it."""
    message = "must be 32 random bytes in base64 (openssl rand -base64 32)"
    text = value.strip().replace("-", "+").replace("_", "/")
    try:
        key = base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError(message) from None
    if len(key) != 32:
        raise ValueError(message)
    return key


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT_ENV_FILE,
        env_file_encoding="utf-8",
        # The shared .env also holds GitHub App and frontend variables this model doesn't use yet.
        extra="ignore",
        frozen=True,
        # A validation error otherwise echoes the whole input, which includes every .env value
        # (webhook secret, database password) into the startup traceback.
        hide_input_in_errors=True,
    )

    # Fails closed: an unset ENV means production rules (https SITE_ORIGIN, no CORS_ORIGINS).
    # Local development sets ENV=local in .env (see .env.example).
    env: Environment = "production"
    # Public origin of the app (Caddy serves / and /api on it). Required: it drives the CSRF
    # Origin check (ADR-0007).
    site_origin: str
    # Required. SQLAlchemy URL of the PostgreSQL database, ``postgresql+psycopg://…``. Holds a
    # password: never log it.
    database_url: str = Field(repr=False)
    # Extra origins accepted by the Origin check and CORS, only when env == "local" (frontend and
    # API on different ports). Comma-separated in the environment.
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    log_level: LogLevel = "INFO"
    # Login throttling (SCRUM-110): failures allowed per (email, client IP) and per client IP
    # within the window before /auth/login answers 429.
    login_max_failures_per_account: int = Field(default=5, ge=1, le=1000)
    login_max_failures_per_ip: int = Field(default=30, ge=1, le=10_000)
    login_throttle_window_seconds: int = Field(default=900, ge=60, le=86_400)
    # Peers whose X-Forwarded-For is trusted for the client IP: the Caddy proxy's address or
    # network (IPs or CIDRs, comma-separated). Empty: trust none and use the socket peer.
    trusted_proxies: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Expected `aud` of GitHub Actions OIDC tokens for POST /releases/ci (ADR-0006); TaskFlow's
    # ci.yml requests its token with the same value. Unset: every CI registration is refused.
    github_oidc_audience: str | None = Field(default=None, min_length=1, max_length=255)
    # Worker (ADR-0004): how often an idle worker polls the jobs table, how long a claimed job is
    # leased before another worker may take it over (a crash mid-job), and the exponential
    # backoff between attempts (base * 2^(attempt-1), capped).
    worker_poll_interval_seconds: float = Field(default=1.0, ge=0.1, le=60)
    worker_job_lease_seconds: int = Field(default=300, ge=10, le=3600)
    worker_backoff_base_seconds: int = Field(default=5, ge=1, le=3600)
    worker_backoff_max_seconds: int = Field(default=600, ge=1, le=86_400)
    # GitHub App (worker only; docs/GITHUB_APP_SETUP.md). Both unset: the worker doesn't run the
    # GitHub jobs (dispatch, installation checks, reconcile), which wait in `pending`.
    github_app_id: int | None = Field(default=None, ge=1)
    # Path to the App's private key (.pem), outside the repository. The key itself never enters
    # the settings object.
    github_app_private_key_path: str | None = Field(default=None, min_length=1)
    # The same key as a value (PEM text), for an App made by the manifest flow (SCRUM-143), whose
    # key is kept encrypted in `instance_settings` and filled in here by `effective_settings`.
    # The path wins when both are set. Never logged or returned.
    github_app_private_key: SecretStr | None = None
    github_api_url: str = "https://api.github.com"
    # The App's OAuth client (worker only; SCRUM-113): the install callback's code is exchanged
    # with these for a user token, to check the Admin can access the installation. Either unset:
    # the worker doesn't run `github.verify_installation`, whose jobs wait in `pending`.
    github_app_client_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]{1,64}$")
    github_app_client_secret: SecretStr | None = None
    # Where GitHub's OAuth endpoints live (`/login/oauth/access_token`).
    github_web_url: str = "https://github.com"
    # The App's URL name (github.com/apps/<slug>), for the Settings page's "Connect" link (API).
    # Unset: the page explains how to install the App by hand.
    github_app_slug: str | None = Field(
        default=None, pattern=r"^[a-z0-9](?:[a-z0-9-]{0,32}[a-z0-9])?$"
    )
    # Reconcile sweep (SCRUM-47): a Deploying deployment with no event for this long has its run
    # read from the API; if GitHub still doesn't know the run this long after the dispatch, the
    # deployment fails with `run_not_found`.
    reconcile_after_seconds: int = Field(default=300, ge=30, le=86_400)
    dispatch_timeout_seconds: int = Field(default=600, ge=60, le=86_400)
    # The longest a deployment may stay Deploying after its dispatch before it fails
    # (`run_failed`, reason `deploy_timeout`), even when GitHub can't be asked.
    deploy_timeout_seconds: int = Field(default=3600, ge=300, le=86_400)
    # HMAC secret of the App's webhook (API). Unset: every delivery is refused (fails closed).
    github_webhook_secret: SecretStr | None = None
    # Health URLs may point at private, loopback and link-local addresses (SSRF guard,
    # app/core/ssrf.py). Local development only: refused when ENV=production.
    health_check_allow_private: bool = False
    # AI assistant (worker only; docs/.claude/rules/ai.md). No key: AI is disabled and every
    # other feature works as before.
    ai_provider: Literal["anthropic"] = "anthropic"
    ai_model: str = Field(default="claude-opus-5-5", pattern=r"^[a-z0-9][a-z0-9.-]{0,99}$")
    ai_api_key: SecretStr | None = None
    ai_timeout_seconds: float = Field(default=120, ge=5, le=600)
    # Key for the encrypted instance settings (ADR-0009): 32 random bytes, base64
    # (`openssl rand -base64 32`). Unset: nothing is stored encrypted and env values are used.
    # PREVIOUS is the key being rotated away from: accepted for decryption only.
    secrets_encryption_key: SecretStr | None = None
    secrets_encryption_key_previous: SecretStr | None = None

    @field_validator("site_origin")
    @classmethod
    def _validate_site_origin(cls, value: str) -> str:
        return _parse_origin(value)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("cors_origins")
    @classmethod
    def _validate_cors_origins(cls, value: list[str]) -> list[str]:
        return [_parse_origin(item) for item in value]

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _split_trusted_proxies(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("trusted_proxies")
    @classmethod
    def _validate_trusted_proxies(cls, value: list[str]) -> list[str]:
        # Each entry must be an address or network; "*" (trust everyone) would let any client
        # pick its own IP and walk around the login throttle.
        try:
            return [str(ipaddress.ip_network(item, strict=False)) for item in value]
        except ValueError:
            raise ValueError("each entry must be an IP address or CIDR network") from None

    @field_validator(
        "github_app_id",
        "github_app_private_key_path",
        "github_app_private_key",
        "github_app_slug",
        "github_app_client_id",
        "github_app_client_secret",
        "github_webhook_secret",
        "ai_api_key",
        "secrets_encryption_key",
        "secrets_encryption_key_previous",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        # .env.example ships `GITHUB_APP_ID=` empty: that means "not configured", not an error.
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("secrets_encryption_key", "secrets_encryption_key_previous")
    @classmethod
    def _validate_encryption_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            decode_encryption_key(value.get_secret_value())
        return value

    @model_validator(mode="after")
    def _previous_key_needs_a_different_current_key(self) -> Self:
        current, previous = self.secrets_encryption_key, self.secrets_encryption_key_previous
        if previous is not None and current is None:
            raise ValueError("SECRETS_ENCRYPTION_KEY_PREVIOUS needs SECRETS_ENCRYPTION_KEY")
        if (
            previous is not None
            and current is not None
            and decode_encryption_key(previous.get_secret_value())
            == decode_encryption_key(current.get_secret_value())
        ):
            raise ValueError("SECRETS_ENCRYPTION_KEY_PREVIOUS must differ from the current key")
        return self

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _require_https_in_production(self) -> Self:
        if self.env == "production" and not self.site_origin.startswith("https://"):
            raise ValueError("SITE_ORIGIN must use https when ENV=production")
        return self

    @model_validator(mode="after")
    def _refuse_private_health_urls_in_production(self) -> Self:
        if self.env == "production" and self.health_check_allow_private:
            raise ValueError("HEALTH_CHECK_ALLOW_PRIVATE must be false when ENV=production")
        return self

    @model_validator(mode="after")
    def _ai_call_fits_in_the_job_lease(self) -> Self:
        # The runner cancels a handler at 90% of the lease; the log fetch (at least
        # AI_LOG_FETCH_MIN_SECONDS), the AI call (no SDK retry) and a margin must all end first,
        # so a slow provider gives a `timeout` report rather than a cancelled, retried job.
        budget = self.worker_job_lease_seconds * 0.9
        needed = self.ai_timeout_seconds + AI_LOG_FETCH_MIN_SECONDS + AI_LEASE_MARGIN_SECONDS
        if self.ai_enabled and needed > budget:
            raise ValueError(
                "AI_TIMEOUT_SECONDS + 10 must not exceed 90% of WORKER_JOB_LEASE_SECONDS"
            )
        return self

    @property
    def secrets_encryption_keys(self) -> tuple[bytes | None, bytes | None]:
        """The (current, previous) AES keys as raw bytes; each ``None`` when unset."""
        current, previous = self.secrets_encryption_key, self.secrets_encryption_key_previous
        return (
            decode_encryption_key(current.get_secret_value()) if current is not None else None,
            decode_encryption_key(previous.get_secret_value()) if previous is not None else None,
        )

    @property
    def ai_enabled(self) -> bool:
        """AI is on only when ``AI_API_KEY`` is set and not blank."""
        key = self.ai_api_key
        return key is not None and bool(key.get_secret_value().strip())

    @property
    def allowed_origins(self) -> frozenset[str]:
        """Origins accepted on unsafe requests: the site origin, plus CORS_ORIGINS in local dev."""
        if self.env == "local":
            return frozenset({self.site_origin, *self.cors_origins})
        return frozenset({self.site_origin})

    @property
    def cors_enabled(self) -> bool:
        return self.env == "local" and bool(self.cors_origins)

    @property
    def missing_github_connect_settings(self) -> tuple[str, ...]:
        """Env var **names** that Settings → GitHub → Connect needs and that are unset, in a
        fixed order: the slug for the install link, the OAuth client for the worker's ownership
        check (SCRUM-113). Names only, never values, so the 409 can say what to fix.
        """
        required = (
            ("GITHUB_APP_SLUG", self.github_app_slug),
            ("GITHUB_APP_CLIENT_ID", self.github_app_client_id),
            ("GITHUB_APP_CLIENT_SECRET", self.github_app_client_secret),
        )
        return tuple(name for name, value in required if value is None)


@lru_cache
def get_settings() -> Settings:
    return Settings()
