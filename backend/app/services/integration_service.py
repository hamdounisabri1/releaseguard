"""The GitHub App integration: link an installation to a workspace, verify it, disconnect it.

The install callback is **untrusted**: its ``installation_id`` comes from a browser redirect and
the API makes no outbound calls (SCRUM-113):

1. **Connect** (``start_github_install``) stores a random ``state`` on the Admin's session (its
   SHA-256, 10 minutes) and puts it on the App's install link.
2. GitHub sends the Admin back with ``installation_id``, an OAuth ``code`` and that ``state``.
   ``connect_github`` holds the caller's membership, claims the state (single use, this session
   only; anything else is a 403 and nothing is written), then records a ``pending`` link holding
   the code and enqueues ``github.verify_installation``, all in one transaction.
3. The worker exchanges the code for a user token, and marks the link ``active`` only if the
   installation is in that user's ``GET /user/installations``; otherwise ``invalid``. The code is
   cleared either way, and the user token is never stored.

Only ``active`` installations are used for dispatches and repository syncs. Once active, the
worker lists the installation's repositories (``github.sync_repositories``) for the picker. The
API only reads that stored list (``list_repositories``) and asks for a fresh one
(``request_repository_sync``, SCRUM-115); it never calls GitHub.
"""

import hashlib
import secrets
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from urllib.parse import urlencode

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, ForbiddenError
from app.core.permissions import Capability
from app.models import InstallationRepository, Integration
from app.models.enums import LINKED_INTEGRATION_STATUSES, IntegrationProvider, IntegrationStatus
from app.models.integrations import INSTALLATION_LINKED, WORKSPACE_PROVIDER_LINKED
from app.repositories import identity as identity_repository
from app.repositories import installation_repositories as repository_store
from app.repositories import integrations as integration_repository
from app.repositories import jobs as job_repository
from app.repositories.installation_repositories import RepositoryRecord, SyncCounts
from app.schemas.integrations import GitHubInstallCallback
from app.schemas.jobs import JobKind, SyncRepositoriesPayload, VerifyInstallationPayload
from app.services.audit import Actor, AuditTarget, record_audit
from app.services.auth_service import Principal
from app.services.authz import ensure_can, ensure_still_can, found
from app.services.jobs import enqueue


class InstallationUnavailableError(ConflictError):
    """Deliberately vague: it doesn't say which workspace holds the installation."""

    code = "installation_unavailable"
    message = "This GitHub App installation can't be linked to this workspace."


class IntegrationExistsError(ConflictError):
    code = "integration_exists"
    message = "The workspace already has a GitHub installation. Disconnect it first."


class InvalidInstallStateError(ForbiddenError):
    """Missing, expired, already used or another session's ``state``: not this Admin's Connect."""

    code = "invalid_install_state"
    message = "This GitHub link expired, was already used or didn't start here. Connect again."


class GitHubNotConnectedError(ConflictError):
    """The workspace has no ``active`` GitHub installation (none, pending, invalid or
    disconnected): there is no repository list to read and nothing to sync or open a PR with.
    """

    code = "github_not_connected"
    message = "Connect a GitHub installation in Settings → GitHub first."


class GitHubAppNotConfiguredError(ConflictError):
    """Connect needs the slug and the OAuth client. ``details.missing`` lists the unset env var
    **names** (never values), so the Admin sees which one to set, and the message says to recreate
    the containers: Compose reads ``.env`` only when it creates them (SCRUM-138).
    """

    code = "github_app_not_configured"

    def __init__(self, missing: Sequence[str]) -> None:
        names = ", ".join(missing)
        verb, pronoun = ("is", "it") if len(missing) == 1 else ("are", "them")
        super().__init__(
            f"The GitHub App isn't fully configured: {names} {verb} empty in the backend's "
            f"environment. Set {pronoun} in the backend and worker environment (.env), then "
            "recreate both containers: a restart keeps the old values.",
            details={"missing": list(missing)},
        )


# How long a Connect may take on GitHub before its state is refused.
INSTALL_STATE_TTL = timedelta(minutes=10)


@dataclass(frozen=True, slots=True)
class InstallationInfo:
    """What the worker learned from GitHub about an installation of our App."""

    account_login: str
    permissions: Mapping[str, str]


class VerificationRefused(StrEnum):
    """Why the worker marked a link ``invalid`` (the audit entry's ``reason``)."""

    NO_USER_AUTHORIZATION = "no_user_authorization"  # a pending link without an OAuth code
    CODE_EXCHANGE_FAILED = "code_exchange_failed"
    NOT_IN_USER_INSTALLATIONS = "not_in_user_installations"
    # The user can see the installation but doesn't control it: not the personal account it is
    # on, or not an admin of every repository an organization's installation covers.
    NOT_INSTALLATION_ADMIN = "not_installation_admin"
    GITHUB_UNREACHABLE = "github_unreachable"


@dataclass(frozen=True, slots=True)
class PendingVerification:
    installation_id: int
    oauth_code: str | None


def _state_hash(state: str) -> bytes:
    return hashlib.sha256(state.encode()).digest()


def _target(integration: Integration) -> AuditTarget:
    return AuditTarget("integration", integration.id)


def list_integrations(db: Session, principal: Principal) -> Sequence[Integration]:
    ensure_can(principal, Capability.MANAGE_GITHUB_INTEGRATION)
    return integration_repository.list_for_workspace(db, principal.workspace_id)


def connect_github(
    db: Session, principal: Principal, data: GitHubInstallCallback
) -> tuple[Integration, bool]:
    """Record the installation as ``pending`` and enqueue its verification. Returns the
    integration and whether it was created (``False``: this installation was already linked
    here, e.g. GitHub's ``setup_action=update`` redirect).

    One transaction. The state is claimed right after the membership is held, and the claim
    commits with the outcome: the link, or a 409 (which uses the state up too). A caller who
    lost the right meanwhile is 403 ``forbidden`` and the state stays unused, like everything
    else a crash before the commit rolls back.
    """
    ensure_can(principal, Capability.MANAGE_GITHUB_INTEGRATION)
    ensure_still_can(db, principal, Capability.MANAGE_GITHUB_INTEGRATION)
    # Before any other write: only the state this session's own Connect issued, once.
    if not identity_repository.claim_github_install_state(
        db, principal.session_id, _state_hash(data.state), datetime.now(UTC)
    ):
        raise InvalidInstallStateError()
    try:
        return _link_installation(db, principal, data)
    except ConflictError:
        db.commit()  # only the claim is pending (the insert's savepoint is rolled back)
        raise


def _link_installation(
    db: Session, principal: Principal, data: GitHubInstallCallback
) -> tuple[Integration, bool]:
    """``connect_github`` after the state claim: commits the link, or raises a ``ConflictError``
    having written nothing.
    """
    workspace_id = principal.workspace_id
    linked = integration_repository.get_linked(db, workspace_id, IntegrationProvider.GITHUB)
    if linked is not None:
        if linked.installation_id == data.installation_id:
            # Its status is read again under the lock: the worker may have verified or refused it
            # meanwhile, or another Admin disconnected it, and only a pending link may hold a code.
            current = integration_repository.get_for_update(db, workspace_id, linked.id)
            if current is not None and current.status == IntegrationStatus.PENDING.value:
                # Still waiting for its check: the newest code is the one GitHub will accept.
                current.oauth_code = data.code
            else:
                # GitHub's "update" redirect (the Admin changed the repository access): the
                # picker's list is stale, so ask for a new one. The code isn't needed. A link
                # that is gone by now is a 409.
                _enqueue_repository_sync(db, principal.actor, workspace_id, linked.id)
            db.commit()
            return linked, False
        raise IntegrationExistsError()

    integration = Integration(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        provider=IntegrationProvider.GITHUB.value,
        installation_id=data.installation_id,
        status=IntegrationStatus.PENDING.value,
        oauth_code=data.code,
    )
    try:
        with db.begin_nested():
            integration_repository.add(db, workspace_id, integration)
    except IntegrityError as exc:
        if INSTALLATION_LINKED in str(exc.orig):
            raise InstallationUnavailableError() from None
        if WORKSPACE_PROVIDER_LINKED in str(exc.orig):  # a concurrent callback won
            raise IntegrationExistsError() from None
        raise
    enqueue(
        db,
        workspace_id,
        JobKind.VERIFY_GITHUB_INSTALLATION,
        VerifyInstallationPayload(integration_id=integration.id),
        dedupe_key=f"{JobKind.VERIFY_GITHUB_INSTALLATION}:{integration.id}",
    )
    record_audit(
        db,
        principal.actor,
        "integration.requested",
        _target(integration),
        {"provider": integration.provider, "installation_id": integration.installation_id},
    )
    db.commit()
    db.refresh(integration)
    return integration, True


def _enqueue_repository_sync(
    db: Session, actor: Actor, workspace_id: uuid.UUID, integration_id: uuid.UUID
) -> bool:
    """Queue one ``github.sync_repositories`` for an ``active`` integration unless one is waiting
    already (so repeated clicks make one job). The integration row is locked, which serializes
    concurrent requests; the status is re-read under the lock, so a disconnect wins. Audited in
    the caller's transaction; the caller commits. Returns whether a job was queued.
    """
    integration = integration_repository.get_for_update(db, workspace_id, integration_id)
    if integration is None or integration.status != IntegrationStatus.ACTIVE.value:
        raise GitHubNotConnectedError()
    prefix = f"{JobKind.SYNC_GITHUB_REPOSITORIES}:{integration.id}:"
    if job_repository.has_pending(db, workspace_id, JobKind.SYNC_GITHUB_REPOSITORIES.value, prefix):
        return False
    # Each request brings its own key: a key stays taken while its job exists (jobs.enqueue).
    enqueue(
        db,
        workspace_id,
        JobKind.SYNC_GITHUB_REPOSITORIES,
        SyncRepositoriesPayload(integration_id=integration.id),
        dedupe_key=f"{prefix}refresh:{uuid.uuid4().hex}",
    )
    record_audit(
        db,
        actor,
        "integration.repositories_refresh_requested",
        _target(integration),
        {"installation_id": integration.installation_id},
    )
    return True


def list_repositories(
    db: Session, principal: Principal, *, page: int, page_size: int
) -> tuple[list[tuple[InstallationRepository, uuid.UUID | None]], int]:
    """One page of the installation's stored repositories, each with the application already
    bound to it. Read from the database only (the worker keeps it fresh).
    """
    ensure_can(principal, Capability.MANAGE_APPLICATIONS)
    integration = integration_repository.get_active_github(db, principal.workspace_id)
    if integration is None:
        raise GitHubNotConnectedError()
    return repository_store.list_page_with_applications(
        db,
        principal.workspace_id,
        integration.id,
        offset=(page - 1) * page_size,
        limit=page_size,
    )


def request_repository_sync(db: Session, principal: Principal) -> bool:
    """Ask the worker to list the installation's repositories again. Returns whether a job was
    queued (``False``: one is already waiting).
    """
    ensure_can(principal, Capability.MANAGE_APPLICATIONS)
    ensure_still_can(db, principal, Capability.MANAGE_APPLICATIONS)
    integration = integration_repository.get_active_github(db, principal.workspace_id)
    if integration is None:
        raise GitHubNotConnectedError()
    queued = _enqueue_repository_sync(db, principal.actor, principal.workspace_id, integration.id)
    db.commit()
    return queued


def disconnect(db: Session, principal: Principal, integration_id: uuid.UUID) -> None:
    """Unlink the installation: the worker stops using it at once (``get_active_github``).
    Idempotent: an integration that is no longer linked is left as it is.
    """
    ensure_can(principal, Capability.MANAGE_GITHUB_INTEGRATION)
    ensure_still_can(db, principal, Capability.MANAGE_GITHUB_INTEGRATION)  # membership first
    integration = found(
        integration_repository.get_for_update(db, principal.workspace_id, integration_id)
    )
    if IntegrationStatus(integration.status) not in LINKED_INTEGRATION_STATUSES:
        return
    previous = integration.status
    integration.status = IntegrationStatus.DISCONNECTED.value
    integration.oauth_code = None
    integration.disconnected_at = datetime.now(UTC)
    # The row stays (history), so the cascade alone wouldn't clear the picker's list.
    repository_store.delete_for_integration(db, principal.workspace_id, integration.id)
    record_audit(
        db,
        principal.actor,
        "integration.disconnected",
        _target(integration),
        {"installation_id": integration.installation_id, "from_status": previous},
    )
    db.commit()


def pending_verification(
    db: Session, workspace_id: uuid.UUID, integration_id: uuid.UUID
) -> PendingVerification | None:
    """The installation to verify and its OAuth code, or ``None`` when the integration is no
    longer pending (disconnected meanwhile, or verified by an earlier attempt).
    """
    integration = integration_repository.get(db, workspace_id, integration_id)
    if integration is None or integration.status != IntegrationStatus.PENDING.value:
        return None
    return PendingVerification(integration.installation_id, integration.oauth_code)


def complete_verification(
    db: Session,
    workspace_id: uuid.UUID,
    integration_id: uuid.UUID,
    result: InstallationInfo | VerificationRefused,
) -> None:
    """Worker side: ``active`` with the account and permissions GitHub reported for the Admin's
    own installation, or ``invalid`` with the reason. The OAuth code is cleared either way. Only
    a still-pending integration changes, so a disconnect in the meantime wins. The caller
    commits (the failure hook runs inside the worker's own transaction).
    """
    integration = integration_repository.get_for_update(db, workspace_id, integration_id)
    if integration is None or integration.status != IntegrationStatus.PENDING.value:
        return
    actor = Actor.system(workspace_id)
    details: dict[str, Any] = {"installation_id": integration.installation_id}
    integration.oauth_code = None
    if isinstance(result, VerificationRefused):
        integration.status = IntegrationStatus.INVALID.value
        record_audit(
            db,
            actor,
            "integration.verification_failed",
            _target(integration),
            details | {"reason": result.value},
        )
    else:
        info = result
        integration.status = IntegrationStatus.ACTIVE.value
        integration.account_login = info.account_login
        integration.permissions_summary = dict(info.permissions)
        integration.connected_at = datetime.now(UTC)
        record_audit(
            db,
            actor,
            "integration.connected",
            _target(integration),
            details | {"account_login": info.account_login, "permissions": dict(info.permissions)},
        )
        # The repository picker's list. The key is used up for good; a refresh brings its own.
        enqueue(
            db,
            workspace_id,
            JobKind.SYNC_GITHUB_REPOSITORIES,
            SyncRepositoriesPayload(integration_id=integration.id),
            dedupe_key=f"{JobKind.SYNC_GITHUB_REPOSITORIES}:{integration.id}:activated",
        )


def active_installation_id(
    db: Session, workspace_id: uuid.UUID, integration_id: uuid.UUID
) -> int | None:
    """The installation to list repositories for, or ``None`` unless the integration is
    ``active`` (pending, invalid and disconnected ones are never synced).
    """
    integration = integration_repository.get(db, workspace_id, integration_id)
    if integration is None or integration.status != IntegrationStatus.ACTIVE.value:
        return None
    return integration.installation_id


def store_repositories(
    db: Session,
    workspace_id: uuid.UUID,
    integration_id: uuid.UUID,
    repositories: Collection[RepositoryRecord],
) -> SyncCounts | None:
    """Worker side: make the stored list equal what GitHub reported. The integration is locked
    and re-checked first, so a disconnect that happened during the GitHub call wins and nothing
    is stored (``None``). Audited only when something changed. The caller commits.
    """
    integration = integration_repository.get_for_update(db, workspace_id, integration_id)
    if integration is None or integration.status != IntegrationStatus.ACTIVE.value:
        return None
    counts = repository_store.replace(
        db, workspace_id, integration_id, repositories, datetime.now(UTC)
    )
    if counts.changed:
        record_audit(
            db,
            Actor.system(workspace_id),
            "integration.repositories_synced",
            _target(integration),
            {"added": counts.added, "updated": counts.updated, "removed": counts.removed},
        )
    return counts


def _install_page(app_slug: str) -> str:
    return f"https://github.com/apps/{app_slug}/installations/new"


def github_install_url(principal: Principal, app_slug: str | None) -> str | None:
    """The App's install page (without a state), or ``None`` when the slug isn't configured: the
    Settings page shows **Connect** only when there is one. Built from configuration only.
    """
    ensure_can(principal, Capability.MANAGE_GITHUB_INTEGRATION)
    return _install_page(app_slug) if app_slug else None


def start_github_install(
    db: Session, principal: Principal, app_slug: str | None, *, missing_settings: Sequence[str]
) -> tuple[str, datetime]:
    """**Connect**: a fresh random ``state`` on this session (replacing any earlier one) and the
    install link that carries it. GitHub echoes it back with the OAuth code, and
    ``connect_github`` accepts only that state, once, within ``INSTALL_STATE_TTL``.

    Refused while any of ``missing_settings`` (``Settings.missing_github_connect_settings``) is
    unset: without the OAuth client the worker can't check the code, which expires (10 minutes)
    while its job waits.
    """
    ensure_can(principal, Capability.MANAGE_GITHUB_INTEGRATION)
    if missing_settings or not app_slug:
        raise GitHubAppNotConfiguredError(missing_settings or ("GITHUB_APP_SLUG",))
    # Before the session is written: the order a removal takes them.
    ensure_still_can(db, principal, Capability.MANAGE_GITHUB_INTEGRATION)
    state = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + INSTALL_STATE_TTL
    identity_repository.set_github_install_state(
        db, principal.session_id, _state_hash(state), expires_at
    )
    record_audit(
        db,
        principal.actor,
        "integration.install_started",
        AuditTarget("workspace", principal.workspace_id),
        {"provider": IntegrationProvider.GITHUB.value, "expires_at": expires_at.isoformat()},
    )
    db.commit()
    return f"{_install_page(app_slug)}?{urlencode({'state': state})}", expires_at
