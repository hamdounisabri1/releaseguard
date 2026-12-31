"""The GitHub App manifest flow, API half (SCRUM-130, ADR-0009).

An Admin starts it (``start``): the API returns the manifest and a single-use ``state`` bound to
the session. The page posts the manifest to GitHub, which redirects back with a one-hour
``code``; ``complete_callback`` holds the caller's membership and session, then claims the state
before any other write (a replay or another session gets 403 and nothing is written), keeps the
code on the registration row and queues the conversion job. The worker does the outbound call
(SCRUM-143): the API never calls GitHub.

Never log, audit, return or put in an error the code, the state, or any credential.
"""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError, ForbiddenError, UnauthorizedError
from app.core.permissions import Capability
from app.models.integrations import (
    APP_REGISTRATION_CONVERTING,
    GitHubAppRegistration,
    GitHubAppRegistrationStatus,
    InstanceSettingName,
)
from app.repositories import github_app_registrations as registrations
from app.repositories import identity
from app.repositories import instance_settings as settings_repository
from app.schemas.jobs import ConvertAppManifestPayload, JobKind
from app.services.audit import AuditTarget, record_audit
from app.services.auth_service import Principal
from app.services.authz import ensure_can, ensure_still_can
from app.services.jobs import enqueue

MANIFEST_STATE_TTL = timedelta(minutes=10)
_NAME_MAX = 34  # GitHub's limit for an App name
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_PERMISSIONS = {
    "actions": "write",
    "contents": "write",
    "pull_requests": "write",
    "workflows": "write",
    "metadata": "read",
}

AppSource = Literal["env", "store"]


class InvalidManifestStateError(ForbiddenError):
    def __init__(self) -> None:
        super().__init__(
            "The GitHub App registration state is missing, expired or already used.",
            code="invalid_manifest_state",
        )


def _state_hash(state: str) -> bytes:
    return hashlib.sha256(state.encode()).digest()


def app_source(db: Session, settings: Settings) -> AppSource | None:
    """Where the configured App comes from: the env wins, then the encrypted store.

    Presence only: the stored value is never decrypted here.
    """
    if settings.github_app_id is not None:
        return "env"
    stored = {row.name for row in settings_repository.list_all(db)}
    return "store" if InstanceSettingName.GITHUB_APP_ID.value in stored else None


def _origin(settings: Settings) -> str:
    return settings.site_origin.rstrip("/")


def build_manifest(settings: Settings) -> dict[str, Any]:
    """The App manifest: the permissions and events of ADR-0008, nothing more."""
    origin = _origin(settings)
    host = urlsplit(origin).hostname or "local"
    manifest: dict[str, Any] = {
        "name": f"ReleaseGuard {host}"[:_NAME_MAX],
        "url": origin,
        "redirect_url": f"{origin}/setup/github-app",
        "callback_urls": [f"{origin}/settings/github"],
        "setup_url": f"{origin}/settings/github",
        "setup_on_update": True,
        "request_oauth_on_install": True,
        "public": False,
        "default_permissions": dict(_PERMISSIONS),
    }
    # GitHub checks a hook URL even when the hook is inactive and refuses one it can't
    # reach, so an App for a local address has no webhook and subscribes to no event.
    if host not in _LOCAL_HOSTS:
        manifest["hook_attributes"] = {"url": f"{origin}/api/v1/github/webhooks", "active": True}
        manifest["default_events"] = ["workflow_run"]
    return manifest


def _post_url(settings: Settings, organization: str | None) -> str:
    base = settings.github_web_url.rstrip("/")
    if organization:
        return f"{base}/organizations/{organization}/settings/apps/new"
    return f"{base}/settings/apps/new"


def start(
    db: Session, principal: Principal, settings: Settings, organization: str | None
) -> tuple[dict[str, Any], str, str, datetime]:
    """Returns (manifest, state, post_url, expires_at). Writes the registration and the audit.

    403 ``forbidden`` when the caller was removed, disabled or demoted while the request ran;
    401 ``unauthorized`` when only their session ended (logout, or a new login).
    """
    ensure_can(principal, Capability.MANAGE_GITHUB_INTEGRATION)
    if app_source(db, settings) is not None:
        raise ConflictError(
            "A GitHub App is already configured for this installation.",
            code="github_app_configured",
        )
    if settings.secrets_encryption_keys[0] is None:
        raise ConflictError(
            "SECRETS_ENCRYPTION_KEY must be set before the App credentials can be stored.",
            code="secrets_key_missing",
        )
    if registrations.is_converting(db):
        raise ConflictError(
            "A GitHub App registration is being completed.",
            code="github_app_conversion_in_progress",
        )
    state = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + MANIFEST_STATE_TTL
    # Locks in the order a removal takes them: the membership, then the session, then the
    # registrations (deleting a session updates the ones that name it).
    ensure_still_can(db, principal, Capability.MANAGE_GITHUB_INTEGRATION)
    if not identity.lock_session(db, principal.session_id):
        raise UnauthorizedError()
    registrations.supersede_awaiting(db)
    row = registrations.add(
        db,
        GitHubAppRegistration(
            workspace_id=principal.workspace_id,
            requested_by_user_id=principal.user_id,
            session_id=principal.session_id,
            status=GitHubAppRegistrationStatus.AWAITING_CALLBACK.value,
            state_hash=_state_hash(state),
            state_expires_at=expires_at,
        ),
    )
    record_audit(
        db,
        principal.actor,
        "github_app.manifest_started",
        AuditTarget("github_app_registration", row.id),
        {"owner": "organization" if organization else "user"},
    )
    db.commit()
    return build_manifest(settings), state, _post_url(settings, organization), expires_at


def _claim(db: Session, principal: Principal, code: str, state: str) -> uuid.UUID:
    state_hash = _state_hash(state)
    now = datetime.now(UTC)
    try:
        with db.begin_nested():
            registration_id = registrations.claim_state(
                db, principal.session_id, state_hash, code, now
            )
    except IntegrityError as exc:
        if APP_REGISTRATION_CONVERTING not in str(exc.orig):
            raise
        # Another registration is converting. The rolled-back claim would leave this state
        # usable, so spend it (the row closes as failed) and commit before answering 409.
        spent = registrations.spend_state(
            db, principal.session_id, state_hash, "conversion_in_progress", now
        )
        if spent is None:  # pragma: no cover (the claim just matched this state)
            raise InvalidManifestStateError from None
        record_audit(
            db,
            principal.actor,
            "github_app.manifest_refused",
            AuditTarget("github_app_registration", spent),
            {"reason": "conversion_in_progress"},
        )
        db.commit()
        raise ConflictError(
            "A GitHub App registration is being completed.",
            code="github_app_conversion_in_progress",
        ) from None
    if registration_id is None:
        raise InvalidManifestStateError
    return registration_id


def complete_callback(
    db: Session, principal: Principal, settings: Settings, code: str, state: str
) -> None:
    """Claim the state, keep the code and queue the conversion. Writes nothing on a bad state.

    The claim, then either the refusal or the job, commit together: every answer after a
    successful claim leaves the state used up, and a ``converting`` row never exists without
    its job (a crash before the commit rolls the claim back with everything else).

    The membership is held first and then the session, the order a removal takes them, before
    the claim writes the registration, which the session's delete has to update (SCRUM-156):
    a removal, role change, logout or login rotation then waits for this request. A caller
    removed, disabled or demoted meanwhile is 403 ``forbidden``; one whose session only ended
    (logout, new login) is 401 ``unauthorized``. Nothing is written in either case.
    """
    ensure_can(principal, Capability.MANAGE_GITHUB_INTEGRATION)
    ensure_still_can(db, principal, Capability.MANAGE_GITHUB_INTEGRATION)
    if not identity.lock_session(db, principal.session_id):
        raise UnauthorizedError()
    registration_id = _claim(db, principal, code, state)
    row = registrations.get_for_update(db, registration_id)
    if row is None:  # pragma: no cover (just claimed, never deleted)
        raise InvalidManifestStateError
    target = AuditTarget("github_app_registration", row.id)
    if app_source(db, settings) is not None:
        registrations.finish(
            db, row, GitHubAppRegistrationStatus.FAILED, failure_reason="already_configured"
        )
        record_audit(
            db,
            principal.actor,
            "github_app.manifest_refused",
            target,
            {"reason": "already_configured"},
        )
        db.commit()
        raise ConflictError(
            "A GitHub App is already configured for this installation.",
            code="github_app_configured",
        )
    enqueue(
        db,
        principal.workspace_id,
        JobKind.CONVERT_GITHUB_APP_MANIFEST,
        ConvertAppManifestPayload(registration_id=row.id),
        dedupe_key=f"{JobKind.CONVERT_GITHUB_APP_MANIFEST}:{row.id}",
    )
    record_audit(db, principal.actor, "github_app.manifest_callback", target)
    db.commit()


def status(
    db: Session, principal: Principal, settings: Settings
) -> tuple[bool, AppSource | None, GitHubAppRegistration | None]:
    """(available, source, latest registration); never the code or the state."""
    ensure_can(principal, Capability.MANAGE_GITHUB_INTEGRATION)
    source = app_source(db, settings)
    latest = registrations.latest(db)
    available = (
        source is None
        and settings.secrets_encryption_keys[0] is not None
        and not registrations.is_converting(db)
    )
    return available, source, latest
