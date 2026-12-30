"""The setup pull request (SCRUM-119, ADR-0008): ReleaseGuard proposes ``deploy.yml`` (and shows
the CI ``register`` job) to the application's repository as a pull request from
``releaseguard/setup``. The user reviews and merges it; nothing is ever written to the default
branch.

API side (``request_setup_pr``): checks the application, the installation and that the files
render (offline, ``setup_templates``), then records the request and enqueues
``github.open_setup_pr`` in one transaction. It never calls GitHub (ADR-0001).

Worker side (``prepare_open`` → GitHub → ``record_opened`` / ``record_needs_permission`` /
``record_failed``): every write is conditional on the row still serving the job's
``request_count``, so a stale attempt changes nothing.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ConflictError
from app.core.permissions import Capability
from app.models import Application, Environment, Integration, SetupPullRequest
from app.models.applications import SETUP_BRANCH
from app.models.enums import (
    ApplicationStatus,
    DeployMethod,
    PullRequestState,
    SetupPullRequestStatus,
)
from app.repositories import applications as application_repository
from app.repositories import environments as environment_repository
from app.repositories import integrations as integration_repository
from app.repositories import setup_pull_requests as setup_repository
from app.schemas.jobs import JobKind, OpenSetupPullRequestPayload
from app.schemas.setup_pull_requests import SetupPullRequestCreate
from app.services.application_service import ApplicationArchivedError
from app.services.audit import Actor, AuditTarget, record_audit
from app.services.auth_service import Principal
from app.services.authz import ensure_can, ensure_still_can, found
from app.services.integration_service import GitHubNotConnectedError
from app.services.jobs import enqueue
from app.services.setup_templates import (
    RenderedSetup,
    SetupParams,
    SetupTemplateError,
    render_setup,
)

S = SetupPullRequestStatus

PULL_REQUEST_TITLE = "Set up ReleaseGuard deployments"
COMMIT_MESSAGE = "ci: add the ReleaseGuard deploy workflow"


class SetupRepositoryIdRequiredError(ConflictError):
    code = "repository_id_required"
    message = (
        "The application has no repository_id: pick the repository from the installation's "
        "list, or set repository_id."
    )


class RepositoryNotInInstallationError(ConflictError):
    code = "repository_not_in_installation"
    message = "The repository isn't in the GitHub account the App is installed on."


class SetupNotRenderableError(ConflictError):
    """A value the setup files need is missing or refused. ``details`` names the field and a
    code only, never the value (it comes from settings or the application).
    """

    code = "setup_not_renderable"
    message = "The setup files can't be generated from the current configuration."


class SetupImpossibleError(Exception):
    """Worker side: the request can't be served however often we retry (``code`` says why)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class SetupTarget:
    """What the worker needs to open the pull request, built from stored rows only."""

    setup_pull_request_id: uuid.UUID
    request_count: int
    installation_id: int
    repository_id: int
    owner: str
    repo: str
    files: dict[str, str]
    title: str
    body: str


def _target(row: SetupPullRequest) -> AuditTarget:
    return AuditTarget("application", row.application_id)


def _in_installation(integration: Integration, application: Application) -> bool:
    login = (integration.account_login or "").casefold()
    return bool(login) and login == application.repository_owner.casefold()


def _render(
    application: Application,
    environments: Sequence[Environment],
    settings: Settings,
    deploy_method: str,
) -> RenderedSetup:
    """Render the setup files, offline. Raises ``SetupNotRenderableError`` (field and code only)."""
    if not settings.github_oidc_audience:
        raise SetupNotRenderableError(details={"field": "oidc_audience", "code": "not_configured"})
    if not settings.github_app_slug:
        raise SetupNotRenderableError(details={"field": "dispatch_actor", "code": "not_configured"})
    params = SetupParams(
        repository_owner=application.repository_owner,
        repository_name=application.repository_name,
        environments=tuple(env.environment_type for env in environments),
        site_origin=settings.site_origin,
        oidc_audience=settings.github_oidc_audience,
        dispatch_actor=f"{settings.github_app_slug}[bot]",
        deploy_method=deploy_method,
    )
    try:
        return render_setup(params)
    except SetupTemplateError as exc:
        raise SetupNotRenderableError(details={"field": exc.field, "code": exc.code}) from None


def _check_ready(
    db: Session, workspace_id: uuid.UUID, application: Application
) -> tuple[Integration, int]:
    """The active installation and the bound repository id, or the API error saying what's
    missing (shared by the request and the worker's re-check).
    """
    if application.status == ApplicationStatus.ARCHIVED.value:
        raise ApplicationArchivedError()
    integration = integration_repository.get_active_github(db, workspace_id)
    if integration is None:
        raise GitHubNotConnectedError()
    if application.repository_id is None:
        raise SetupRepositoryIdRequiredError()
    if not _in_installation(integration, application):
        raise RepositoryNotInInstallationError()
    return integration, application.repository_id


def request_setup_pr(
    db: Session,
    principal: Principal,
    application_id: uuid.UUID,
    body: SetupPullRequestCreate,
    settings: Settings,
) -> SetupPullRequest:
    """Record a setup pull request request and enqueue the worker job, in one transaction.

    A request still ``requested`` with the same ``deploy_method`` is returned as it is (no
    second job). Otherwise (a new request, a retry, or another method while one is on its way,
    which supersedes it) the row is (re)set to ``requested`` with the next ``request_count`` and
    a job of its own; the older job then writes nothing. A previous pull request's number and
    URL stay, because a retry updates that same pull request.
    """
    ensure_can(principal, Capability.MANAGE_APPLICATIONS)
    ensure_still_can(db, principal, Capability.MANAGE_APPLICATIONS)  # membership first
    workspace_id = principal.workspace_id
    # The lock serializes concurrent requests for one application (the row insert below).
    application = found(application_repository.get_for_update(db, workspace_id, application_id))
    _check_ready(db, workspace_id, application)
    environments = environment_repository.list_for_application(db, workspace_id, application.id)
    deploy_method = DeployMethod(body.deploy_method).value
    _render(application, environments, settings, deploy_method)  # dry run: refuse now, not later

    row = setup_repository.get_for_application(db, workspace_id, application.id, for_update=True)
    if row is not None and row.status == S.REQUESTED.value and row.deploy_method == deploy_method:
        db.commit()  # the same request is still on its way: no second job
        return row
    if row is None:
        row = setup_repository.add(
            db,
            workspace_id,
            SetupPullRequest(
                id=uuid.uuid4(),
                workspace_id=workspace_id,
                application_id=application.id,
                status=S.REQUESTED.value,
                deploy_method=deploy_method,
                request_count=1,
                head_branch=SETUP_BRANCH,
                requested_by=principal.user_id,
            ),
        )
    else:
        row.status = S.REQUESTED.value
        row.deploy_method = deploy_method
        row.request_count += 1
        row.permission_url = None
        row.error_code = None
        row.pr_state = None  # the job that opens (or updates) the pull request sets it again
        row.pr_checked_at = None
        row.requested_by = principal.user_id
        db.flush()
    enqueue(
        db,
        workspace_id,
        JobKind.OPEN_SETUP_PR,
        OpenSetupPullRequestPayload(setup_pull_request_id=row.id, request_count=row.request_count),
        dedupe_key=f"{JobKind.OPEN_SETUP_PR}:{row.id}:{row.request_count}",
    )
    record_audit(
        db,
        principal.actor,
        "application.setup_pr_requested",
        _target(row),
        {
            "setup_pull_request_id": row.id,
            "deploy_method": deploy_method,
            "request_count": row.request_count,
        },
    )
    db.commit()
    db.refresh(row)
    return row


def get_setup_pr(db: Session, principal: Principal, application_id: uuid.UUID) -> SetupPullRequest:
    """The application's setup pull request; 404 when none was requested (or another
    workspace's application).
    """
    ensure_can(principal, Capability.VIEW)
    application = found(application_repository.get(db, principal.workspace_id, application_id))
    return found(setup_repository.get_for_application(db, principal.workspace_id, application.id))


# --- worker side ---------------------------------------------------------------------------


def pull_request_body(rendered: RenderedSetup, deploy_method: str) -> str:
    """Fixed text plus the rendered ``register`` job (already allowlist-checked values only)."""
    if deploy_method == DeployMethod.SSH_COMPOSE.value:
        deploy_steps = (
            "- On each GitHub environment, set the variables `DEPLOY_HOST` and `DEPLOY_USER` and "
            "the secrets `DEPLOY_SSH_KEY` and `DEPLOY_KNOWN_HOSTS` (ReleaseGuard never sets "
            "deploy keys or secrets)."
        )
    else:
        deploy_steps = (
            "- Replace the step marked `# RELEASEGUARD: replace this step` in `deploy.yml` with "
            "your deploy; until then every run fails on purpose."
        )
    return "\n".join(
        [
            "ReleaseGuard proposes the workflow it dispatches for every deployment and rollback.",
            "Nothing here runs until you merge it; review it like any other change.",
            "",
            "## What this adds",
            "",
            "- `.github/workflows/deploy.yml`: `workflow_dispatch` only, with the four inputs "
            "ReleaseGuard sends; it deploys one image by digest and refuses runs not started by "
            "ReleaseGuard's App.",
            "",
            "## Add the release registration job to your CI",
            "",
            "Add this job under `jobs:` of the CI workflow that builds and pushes your image "
            "(ReleaseGuard's URL and OIDC audience are already filled in):",
            "",
            "```yaml",
            rendered.ci_job.rstrip("\n"),
            "```",
            "",
            "## Manual steps",
            "",
            deploy_steps,
            "- Protect the default branch with a ruleset that requires a reviewed pull request, "
            "with no bypass for the App.",
            "- Give every GitHub environment a deployment-branch policy that allows only the "
            "default branch, and no required reviewers (ReleaseGuard is the approval gate).",
            "",
            "Opened by ReleaseGuard from the `releaseguard/setup` branch. A new setup request "
            "from ReleaseGuard force-updates `releaseguard/setup` from the default branch, so "
            "commits pushed to that branch are replaced: to change `deploy.yml`, merge this pull "
            "request first and edit it on the default branch.",
        ]
    )


def _current(
    db: Session, workspace_id: uuid.UUID, setup_id: uuid.UUID, request_count: int
) -> SetupPullRequest | None:
    """The row, locked, if it still serves ``request_count`` and is ``requested``."""
    row = setup_repository.get_for_update(db, workspace_id, setup_id)
    if row is None or row.request_count != request_count or row.status != S.REQUESTED.value:
        return None
    return row


def prepare_open(
    db: Session,
    workspace_id: uuid.UUID,
    setup_id: uuid.UUID,
    request_count: int,
    settings: Settings,
) -> SetupTarget | None:
    """What to send, or ``None`` when the row no longer serves this request. Re-checks
    everything the request checked; a check that fails now raises ``SetupImpossibleError``
    with the API error's code. Never commits.
    """
    row = _current(db, workspace_id, setup_id, request_count)
    if row is None:
        return None
    application = application_repository.get(db, workspace_id, row.application_id)
    if application is None:  # impossible: composite FK
        raise LookupError("setup pull request without its application")
    try:
        integration, repository_id = _check_ready(db, workspace_id, application)
        environments = environment_repository.list_for_application(db, workspace_id, application.id)
        rendered = _render(application, environments, settings, row.deploy_method)
    except ConflictError as exc:
        raise SetupImpossibleError(exc.code) from None
    return SetupTarget(
        setup_pull_request_id=row.id,
        request_count=row.request_count,
        installation_id=integration.installation_id,
        repository_id=repository_id,
        owner=application.repository_owner,
        repo=application.repository_name,
        files=dict(rendered.files),
        title=PULL_REQUEST_TITLE,
        body=pull_request_body(rendered, row.deploy_method),
    )


def _finish(
    db: Session,
    workspace_id: uuid.UUID,
    setup_id: uuid.UUID,
    request_count: int,
    *,
    action: str,
    changes: dict[str, Any],
    installation_id: int | None = None,
) -> bool:
    """Write the job's outcome if the row still serves ``request_count``. With
    ``installation_id``, the outcome stands only while that installation is still the
    workspace's active one; otherwise the row is ``failed`` (``github_not_connected``), still
    keeping the pull request GitHub reported. The caller commits.
    """
    row = _current(db, workspace_id, setup_id, request_count)
    if row is None:
        return False
    if installation_id is not None:
        active = integration_repository.get_active_github(db, workspace_id)
        if active is None or active.installation_id != installation_id:
            # Disconnected (or replaced) during the GitHub call: not the installation's outcome
            # any more, but the pull request exists on GitHub, so keep where it is.
            pull_request = {
                field: changes[field]
                for field in ("pr_number", "pr_url", "base_branch", "pr_state", "pr_checked_at")
                if field in changes
            }
            changes = {
                "status": S.FAILED.value,
                "error_code": GitHubNotConnectedError.code,
                "permission_url": None,
            } | pull_request
            action = "application.setup_pr_failed"
    for field, value in changes.items():
        setattr(row, field, value)
    db.flush()
    record_audit(
        db,
        Actor.system(workspace_id),
        action,
        _target(row),
        {"setup_pull_request_id": row.id, "request_count": request_count}
        | {k: v for k, v in changes.items() if k != "status"},
    )
    return True


def record_opened(
    db: Session,
    workspace_id: uuid.UUID,
    setup_id: uuid.UUID,
    request_count: int,
    *,
    installation_id: int,
    number: int,
    url: str,
    base_branch: str,
) -> bool:
    """``opened`` with the pull request's number and URL, if ``installation_id`` (the one the
    job used) is still the workspace's active installation. ``False`` (nothing written) when the
    row no longer serves this request. Never commits.
    """
    return _finish(
        db,
        workspace_id,
        setup_id,
        request_count,
        action="application.setup_pr_opened",
        changes={
            "status": S.OPENED.value,
            "pr_number": number,
            "pr_url": url,
            "base_branch": base_branch,
            "pr_state": PullRequestState.OPEN.value,
            "pr_checked_at": None,
            "error_code": None,
            "permission_url": None,
        },
        installation_id=installation_id,
    )


def record_needs_permission(
    db: Session, workspace_id: uuid.UUID, setup_id: uuid.UUID, request_count: int, *, url: str
) -> bool:
    return _finish(
        db,
        workspace_id,
        setup_id,
        request_count,
        action="application.setup_pr_needs_permission",
        changes={"status": S.NEEDS_PERMISSION.value, "permission_url": url},
    )


def record_failed(
    db: Session, workspace_id: uuid.UUID, setup_id: uuid.UUID, request_count: int, *, code: str
) -> bool:
    return _finish(
        db,
        workspace_id,
        setup_id,
        request_count,
        action="application.setup_pr_failed",
        changes={"status": S.FAILED.value, "error_code": code},
    )


# --- pull request state refresh (SCRUM-120) ------------------------------------------------


@dataclass(frozen=True, slots=True)
class RefreshTarget:
    """What the refresh job asks GitHub, built from stored rows only."""

    setup_pull_request_id: uuid.UUID
    installation_id: int
    repository_id: int
    pr_number: int


def prepare_refresh(
    db: Session, workspace_id: uuid.UUID, setup_id: uuid.UUID, pr_number: int
) -> RefreshTarget | None:
    """What to ask GitHub, or ``None`` when there is nothing to refresh: the row isn't an
    ``opened`` pull request still last seen ``open`` with this number, the application is gone,
    archived or unbound, or the workspace has no active installation of the repository's owner.
    Never commits.
    """
    row = setup_repository.get(db, workspace_id, setup_id)
    if (
        row is None
        or row.status != S.OPENED.value
        or row.pr_state != PullRequestState.OPEN.value
        or row.pr_number != pr_number
    ):
        return None
    application = application_repository.get(db, workspace_id, row.application_id)
    integration = integration_repository.get_active_github(db, workspace_id)
    if (
        application is None
        or application.status == ApplicationStatus.ARCHIVED.value
        or application.repository_id is None
        or integration is None
        or not _in_installation(integration, application)
    ):
        return None
    return RefreshTarget(
        setup_pull_request_id=row.id,
        installation_id=integration.installation_id,
        repository_id=application.repository_id,
        pr_number=pr_number,
    )


def mark_checked(
    db: Session, workspace_id: uuid.UUID, setup_id: uuid.UUID, pr_number: int, now: datetime
) -> bool:
    """Stamp ``pr_checked_at`` on a pull request still last seen ``open`` that the refresh
    couldn't read (skipped, or refused by GitHub), leaving ``pr_state`` as it is, so the
    sweep's oldest-check-first order moves on to the others. Never commits.
    """
    row = setup_repository.get_for_update(db, workspace_id, setup_id)
    if (
        row is None
        or row.status != S.OPENED.value
        or row.pr_state != PullRequestState.OPEN.value
        or row.pr_number != pr_number
    ):
        return False
    row.pr_checked_at = now
    db.flush()
    return True


def record_pr_state(
    db: Session,
    workspace_id: uuid.UUID,
    setup_id: uuid.UUID,
    *,
    pr_number: int,
    installation_id: int,
    state: PullRequestState,
    now: datetime,
) -> bool:
    """Store what GitHub said about pull request ``pr_number``, if the row still is that
    ``opened`` pull request and ``installation_id`` (the one the job used) is still the
    workspace's active one. Audits a change of state. ``merged`` is final: a late ``open`` or
    ``closed`` answer (a read that was in flight) writes nothing. ``False`` when nothing was
    written. Never commits.
    """
    row = setup_repository.get_for_update(db, workspace_id, setup_id)
    if row is None or row.status != S.OPENED.value or row.pr_number != pr_number:
        return False
    if row.pr_state == PullRequestState.MERGED.value and state != PullRequestState.MERGED:
        return False
    active = integration_repository.get_active_github(db, workspace_id)
    if active is None or active.installation_id != installation_id:
        return False
    previous = row.pr_state
    row.pr_state = state.value
    row.pr_checked_at = now
    db.flush()
    if previous != state.value:
        record_audit(
            db,
            Actor.system(workspace_id),
            "application.setup_pr_state_changed",
            _target(row),
            {
                "setup_pull_request_id": row.id,
                "pr_number": pr_number,
                "changes": {"pr_state": {"from": previous, "to": state.value}},
            },
        )
    return True
