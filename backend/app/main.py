"""ASGI entrypoint: ``uvicorn app.main:app``."""

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.api.health import router as health_router
from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.oidc import OidcVerifier
from app.core.request_id import REQUEST_ID_HEADER, RequestIdMiddleware
from app.core.security import OriginCheckMiddleware
from app.db.session import create_db_engine, create_session_factory
from app.schemas.errors import COMMON_ERROR_RESPONSES
from app.services import auth_service, instance_settings_service

API_VERSION = "0.1.0"


SETTINGS_REFRESH_SECONDS = 15.0


def _check_instance_settings(app: FastAPI) -> None:
    """Stored settings must be readable with the configured key; move rows off PREVIOUS."""
    with app.state.session_factory() as db:
        instance_settings_service.check_key(db, app.state.env_settings)
        instance_settings_service.rotate(db, app.state.env_settings)


def _refresh_settings(app: FastAPI, *, force: bool = False) -> bool:
    """Make ``app.state.settings`` the environment's plus the stored credentials (ADR-0009).

    Only when the store changed since the last read (a GitHub App created from the manifest flow
    is stored by the worker, SCRUM-143), so the API picks it up without a restart. Middleware,
    made at startup, keeps the environment's values.
    """
    with app.state.session_factory() as db:
        fingerprint = instance_settings_service.fingerprint(db)
        if not force and fingerprint == app.state.settings_fingerprint:
            return False
        settings = instance_settings_service.effective_settings(db, app.state.env_settings)
    app.state.settings = settings
    app.state.settings_fingerprint = fingerprint
    return True


async def _refresh_settings_forever(app: FastAPI) -> None:
    logger = get_logger(__name__)
    while True:
        await asyncio.sleep(SETTINGS_REFRESH_SECONDS)
        try:
            await asyncio.to_thread(_refresh_settings, app)
        except Exception as exc:  # never stop the API over a refresh; class name only
            logger.error("settings.refresh_failed", error=type(exc).__name__)


def _announce_setup_token(app: FastAPI) -> None:
    """While no workspace exists, make a fresh setup token and print it once (ADR-0009).

    A single line on stderr, never through structlog (a `token` field is redacted there, and
    log shippers keep logs): whoever runs the backend reads it from the console or the container
    log. It replaces the previous token, so an old line can't open the instance.
    """
    with app.state.session_factory() as db:
        issued = auth_service.ensure_setup_token(db)
    if issued is None:
        return
    if issued.token is None:
        # Another API process (several workers, or a restart moments ago) issued it: its banner
        # holds the valid token, and printing a new one would make that line stale.
        print(
            "ReleaseGuard first-run setup: a token was issued by another API process less than "
            "a minute ago; use the token on that process's banner line.",
            file=sys.stderr,
            flush=True,
        )
        return
    print(f"ReleaseGuard first-run setup token: {issued.token}", file=sys.stderr, flush=True)
    get_logger(__name__).warning("setup.token_issued", hint="read the setup token on stderr")


def _startup(app: FastAPI) -> None:
    _check_instance_settings(app)
    _refresh_settings(app, force=True)
    _announce_setup_token(app)


# A schema that isn't migrated yet: the tables the startup checks read don't exist.
_UNDEFINED_TABLE = "42P01"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # A wrong or missing SECRETS_ENCRYPTION_KEY with rows stored raises SecretsKeyError (fixed
    # message, no values) and the API doesn't start. An unreachable or unmigrated database only
    # warns: the app starts without one and /readyz reports it, and every later read of the
    # stored settings decrypts each row, so a wrong key still fails there. Any other database
    # error stops startup with its class and SQLSTATE only: Postgres's message can echo values.
    try:
        await asyncio.to_thread(_startup, app)
    except DBAPIError as error:
        sqlstate = getattr(error.orig, "sqlstate", None)
        logger = get_logger(__name__)
        if isinstance(error, OperationalError) or (
            isinstance(error, ProgrammingError) and sqlstate == _UNDEFINED_TABLE
        ):
            logger.warning(
                "startup.checks_skipped",
                reason="database_unreachable"
                if isinstance(error, OperationalError)
                else "schema_not_migrated",
                hint="no key check ran and no setup token was issued: restart the backend "
                "once the database is reachable and migrated",
            )
        else:
            logger.error("startup.failed", error_name=type(error.orig).__name__, sqlstate=sqlstate)
            raise RuntimeError(
                "startup checks failed with a database error (see the startup.failed log line)"
            ) from None
    refresher = asyncio.create_task(_refresh_settings_forever(app))
    try:
        yield
    finally:
        refresher.cancel()
        with suppress(asyncio.CancelledError):
            await refresher


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(
        title="ReleaseGuard API",
        version=API_VERSION,
        description="Deployment approval and rollback manager.",
        # Documents the real error shape on every route (and replaces FastAPI's default 422).
        responses=COMMON_ERROR_RESPONSES,
        lifespan=lifespan,
    )
    # `settings` adds the credentials kept in instance_settings once the lifespan has read them;
    # `env_settings` stays the environment's own (which App source is configured).
    app.state.env_settings = settings
    app.state.settings = settings
    app.state.settings_fingerprint = None
    # Lazy: nothing connects until the first query, so the app starts without a database
    # (/readyz reports it).
    app.state.engine = create_db_engine(settings.database_url)
    app.state.session_factory = create_session_factory(app.state.engine)
    # Verifies CI tokens for POST /releases/ci; fetches GitHub's JWKS lazily, on first use.
    app.state.oidc_verifier = OidcVerifier.for_github(settings.github_oidc_audience)

    register_exception_handlers(app)

    # add_middleware wraps the stack, so the last one added runs first.
    app.add_middleware(OriginCheckMiddleware, allowed_origins=settings.allowed_origins)
    if settings.cors_enabled:  # local development only: frontend and API on different ports
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Content-Type", "Idempotency-Key", REQUEST_ID_HEADER],
            expose_headers=[REQUEST_ID_HEADER],
        )
    # Outermost, so every response (a CSRF 403 or a CORS preflight too) carries the request id.
    app.add_middleware(RequestIdMiddleware)
    # Outermost of all: the client address comes from X-Forwarded-For only when the socket peer
    # is a configured proxy (Caddy); anyone else's header is ignored. Login throttling keys on it.
    # Run uvicorn with --no-proxy-headers: its CLI otherwise trusts X-Forwarded-For from
    # loopback on its own, whatever TRUSTED_PROXIES says.
    if settings.trusted_proxies:
        app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=settings.trusted_proxies)
    elif settings.env == "production":
        # Behind Caddy every request would come from the proxy's address, so all clients would
        # share one login-throttle bucket: a few bad passwords would lock everyone out.
        get_logger(__name__).warning(
            "TRUSTED_PROXIES is empty in production: the login throttle keys every client on "
            "the reverse proxy's address; set it to Caddy's address or network"
        )

    app.include_router(health_router)
    app.include_router(api_router)
    return app


# Built at import time so a missing or invalid setting stops the process at startup.
app = create_app()
