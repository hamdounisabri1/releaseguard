"""The connection checklist (SCRUM-120): how far an application is from "connected", built only
from data ReleaseGuard already has. Read-only: it never calls GitHub and never writes (the worker
keeps the setup pull request's state fresh, ``github.refresh_setup_pr``).

Items, in order: the GitHub App, the repository in the synced list, ``repository_id``, the setup
pull request, the first release and the first successful deployment, then one ``health_url``
item per environment (SCRUM-139: its URL and newest ``test`` check). Each is ``done``,
``pending`` (not yet) or ``failed`` (with a ``fix_hint``).
"""

import uuid

from sqlalchemy.orm import Session

from app.core.permissions import Capability
from app.core.ssrf import redact_health_url
from app.models import Application, Environment, Integration, SetupPullRequest
from app.models.enums import (
    DeploymentErrorCode,
    DeploymentStatus,
    HealthCheckKind,
    HealthCheckOutcome,
    IntegrationProvider,
    IntegrationStatus,
    PullRequestState,
    SetupPullRequestStatus,
)
from app.repositories import applications as application_repository
from app.repositories import deployments as deployment_repository
from app.repositories import environments as environment_repository
from app.repositories import health_checks as health_repository
from app.repositories import installation_repositories as repository_store
from app.repositories import integrations as integration_repository
from app.repositories import releases as release_repository
from app.repositories import setup_pull_requests as setup_repository
from app.schemas.connection import (
    ConnectionItemKey,
    ConnectionItemOut,
    ConnectionItemStatus,
    ConnectionOut,
)
from app.services.auth_service import Principal
from app.services.authz import ensure_can, found

DONE = ConnectionItemStatus.DONE
PENDING = ConnectionItemStatus.PENDING
FAILED = ConnectionItemStatus.FAILED

_GITHUB = IntegrationProvider.GITHUB

GUIDE = "docs/CONNECT_YOUR_REPOSITORY.md"
GUIDE_WHAT_CONNECT_DOES = f"{GUIDE}#what-connect-does"
GUIDE_APP = f"{GUIDE}#1-app-installed"
GUIDE_CI = f"{GUIDE}#2-ci-registers-every-release"
GUIDE_DEPLOY = f"{GUIDE}#3-deployyml"
GUIDE_MANUAL = f"{GUIDE}#manual-steps-releaseguard-never-does"
GUIDE_HEALTH = f"{GUIDE}#health-url"


def _item(
    key: ConnectionItemKey,
    status: ConnectionItemStatus,
    detail: str,
    fix_hint: str | None = None,
    guide_url: str | None = None,
) -> ConnectionItemOut:
    return ConnectionItemOut(
        key=key,
        status=status,
        detail=detail,
        fix_hint=None if status is DONE else fix_hint,
        guide_url=guide_url,
    )


def _github_integration(db: Session, workspace_id: uuid.UUID) -> Integration | None:
    """The workspace's current installation: the linked (pending or active) one, else the
    newest one, which then says why there is none (disconnected, invalid).
    """
    linked = integration_repository.get_linked(db, workspace_id, _GITHUB)
    if linked is not None:
        return linked
    history = integration_repository.list_for_workspace(db, workspace_id)
    return history[0] if history else None


def _github_app(integration: Integration | None) -> ConnectionItemOut:
    key = ConnectionItemKey.GITHUB_APP
    if integration is None:
        return _item(
            key,
            PENDING,
            "The GitHub App isn't installed yet.",
            "An Admin installs the App in Settings, GitHub (Connect GitHub).",
            GUIDE_APP,
        )
    if integration.status == IntegrationStatus.ACTIVE.value:
        return _item(key, DONE, "The GitHub App is installed and verified.", None, GUIDE_APP)
    if integration.status == IntegrationStatus.PENDING.value:
        return _item(
            key,
            PENDING,
            "ReleaseGuard is still checking the installation with GitHub.",
            "Wait a moment and reload. If it stays pending, connect GitHub again in Settings.",
            GUIDE_APP,
        )
    removed = integration.status == IntegrationStatus.DISCONNECTED.value
    return _item(
        key,
        FAILED,
        "The GitHub App installation was disconnected."
        if removed
        else "GitHub doesn't know this installation any more.",
        "An Admin installs the App again in Settings, GitHub (Connect GitHub).",
        GUIDE_APP,
    )


def _repository_listed(
    db: Session, application: Application, integration: Integration | None
) -> ConnectionItemOut:
    key = ConnectionItemKey.REPOSITORY_LISTED
    if integration is None or integration.status != IntegrationStatus.ACTIVE.value:
        return _item(
            key,
            PENDING,
            "Waiting for the GitHub App.",
            "Install the GitHub App first.",
            GUIDE_APP,
        )
    if application.repository_id is not None:
        # Bound by id: a rename on GitHub doesn't hide it.
        listed = repository_store.get_by_github_id(
            db, application.workspace_id, integration.id, application.repository_id
        )
    else:
        listed = repository_store.find_by_owner_name(
            db,
            application.workspace_id,
            integration.id,
            application.repository_owner,
            application.repository_name,
        )
    if listed is not None:
        return _item(key, DONE, "The App can access the repository.", None, GUIDE_APP)
    return _item(
        key,
        FAILED,
        "The repository isn't in the list of repositories the App can access.",
        "Grant the App access to the repository in its installation settings on GitHub, then "
        "refresh the list in ReleaseGuard.",
        GUIDE_APP,
    )


def _repository_id(application: Application, listed: ConnectionItemOut) -> ConnectionItemOut:
    key = ConnectionItemKey.REPOSITORY_ID
    if application.repository_id is not None:
        return _item(key, DONE, "The application is bound to its GitHub repository.")
    hint = (
        "Edit the application and pick the repository from the list."
        if listed.status is DONE
        else "Edit the application and set repository_id once the App can access the repository."
    )
    return _item(
        key,
        PENDING,
        "The application has no repository id: CI can't register releases without it.",
        hint,
        GUIDE_CI,
    )


_SETUP_FAILURE_HINTS = {
    "branch_refused": "The repository's default branch is named releaseguard/setup. Rename it "
    "on GitHub, then request the setup pull request again.",
    "repository_not_in_installation": "The App can't reach the repository. Check its access on "
    "GitHub, then request the setup pull request again.",
    "github_not_connected": "Connect the GitHub App, then request the setup pull request again.",
    "repository_id_required": "Set the application's repository id, then request the setup pull "
    "request again.",
    "setup_not_renderable": "ReleaseGuard's configuration can't render the setup files: ask the "
    "operator to check the OIDC audience and App slug.",
}


def _setup_pull_request(row: SetupPullRequest | None, *, deployed: bool) -> ConnectionItemOut:
    key = ConnectionItemKey.SETUP_PULL_REQUEST
    merged = row is not None and row.pr_state == PullRequestState.MERGED.value
    if deployed and not merged:
        # A repository set up by hand (no pull request, or one never merged) can still complete:
        # a deployment succeeded, so deploy.yml is on the default branch.
        return _item(key, DONE, "deploy.yml is on the default branch: a deployment succeeded.")
    if row is None:
        return _item(
            key,
            PENDING,
            "No setup pull request was requested yet.",
            "Request the setup pull request: it adds deploy.yml for you to review and merge.",
            GUIDE_WHAT_CONNECT_DOES,
        )
    if row.status == SetupPullRequestStatus.REQUESTED.value:
        return _item(
            key,
            PENDING,
            "ReleaseGuard is opening the setup pull request.",
            "Reload in a moment.",
            GUIDE_WHAT_CONNECT_DOES,
        )
    if row.status == SetupPullRequestStatus.NEEDS_PERMISSION.value:
        where = f" at {row.permission_url}" if row.permission_url else " on GitHub"
        return _item(
            key,
            FAILED,
            "The App lacks a permission the setup pull request needs.",
            f"An Admin accepts the App's new permissions{where}, then requests the setup pull "
            "request again.",
            GUIDE_WHAT_CONNECT_DOES,
        )
    if row.status == SetupPullRequestStatus.FAILED.value:
        hint = _SETUP_FAILURE_HINTS.get(
            row.error_code or "", "Request the setup pull request again."
        )
        return _item(
            key,
            FAILED,
            "The setup pull request couldn't be opened"
            + (f" ({row.error_code})." if row.error_code else "."),
            hint,
            GUIDE_WHAT_CONNECT_DOES,
        )
    number = f"#{row.pr_number}" if row.pr_number else "(number unknown)"
    if row.pr_state == PullRequestState.MERGED.value:
        return _item(key, DONE, f"The setup pull request {number} is merged.")
    if row.pr_state == PullRequestState.CLOSED.value:
        return _item(
            key,
            FAILED,
            f"The setup pull request {number} was closed without merging.",
            "Request the setup pull request again to open a new one: a pull request reopened on "
            "GitHub isn't checked again.",
            GUIDE_WHAT_CONNECT_DOES,
        )
    return _item(
        key,
        PENDING,
        f"The setup pull request {number} is open.",
        f"Review and merge pull request {number}; ReleaseGuard never merges it.",
        GUIDE_WHAT_CONNECT_DOES,
    )


def _first_release(db: Session, application: Application) -> ConnectionItemOut:
    key = ConnectionItemKey.FIRST_RELEASE
    if release_repository.exists_for_application(db, application.workspace_id, application.id):
        return _item(key, DONE, "A release was registered.")
    return _item(
        key,
        PENDING,
        "No release registered yet.",
        "Add the register job to your CI workflow and push to the default branch.",
        GUIDE_CI,
    )


def _first_deployment(db: Session, application: Application) -> ConnectionItemOut:
    key = ConnectionItemKey.FIRST_DEPLOYMENT
    workspace_id = application.workspace_id
    if deployment_repository.has_succeeded_for_application(db, workspace_id, application.id):
        return _item(key, DONE, "A deployment succeeded.")
    latest = deployment_repository.latest_for_application(db, workspace_id, application.id)
    if latest is None or latest.status != DeploymentStatus.FAILED.value:
        return _item(
            key,
            PENDING,
            "No deployment has succeeded yet.",
            "Deploy a release to an environment.",
            GUIDE_DEPLOY,
        )
    code = latest.error_code
    if code in (DeploymentErrorCode.DISPATCH_FAILED.value, DeploymentErrorCode.RUN_NOT_FOUND.value):
        return _item(
            key,
            FAILED,
            f"ReleaseGuard couldn't start the deploy workflow, or couldn't find its run ({code}).",
            "Check that .github/workflows/deploy.yml is on the default branch, takes the four "
            "inputs and sets run-name to deploy-<deployment_id>.",
            GUIDE_DEPLOY,
        )
    if code == DeploymentErrorCode.RUN_FAILED.value:
        return _item(
            key,
            FAILED,
            "The deploy workflow run failed (run_failed).",
            "Open the run on GitHub to see which step failed. Check the deploy variables and "
            "secrets of the environment (Manual steps).",
            GUIDE_MANUAL,
        )
    return _item(
        key,
        FAILED,
        "The last deployment failed" + (f" ({code})." if code else "."),
        "Open the deployment for details, then deploy again.",
        GUIDE_DEPLOY,
    )


def _health_url(db: Session, environment: Environment) -> ConnectionItemOut:
    """One item per environment: its health URL and the newest ``test`` check (SCRUM-139)."""
    key = ConnectionItemKey.HEALTH_URL
    label = environment.environment_type

    def item(
        status: ConnectionItemStatus, detail: str, hint: str | None = None
    ) -> ConnectionItemOut:
        return _item(key, status, detail, hint, GUIDE_HEALTH).model_copy(
            update={"environment_id": environment.id, "environment_type": label}
        )

    if environment.health_url is None:
        return item(
            PENDING,
            f"No health URL for {label}.",
            "Set the health URL in the environment settings, then Test it.",
        )
    shown = redact_health_url(environment.health_url)
    test = health_repository.latest_for_environment(
        db, environment.workspace_id, environment.id, kind=HealthCheckKind.TEST.value
    )
    if test is None:
        return item(
            PENDING,
            f"The health URL {shown} hasn't been tested yet.",
            "Test it in the environment settings.",
        )
    if test.outcome == HealthCheckOutcome.PASS.value:
        return item(
            DONE,
            f"{shown} answered {test.http_status} in {test.response_time_ms} ms.",
        )
    reason = test.error_message or test.outcome
    return item(
        FAILED,
        f"The last test of {shown} failed ({test.outcome}: {reason}).",
        "Fix the URL in the environment settings, then Test again.",
    )


def get_connection(db: Session, principal: Principal, application_id: uuid.UUID) -> ConnectionOut:
    """The checklist for one application; 404 for another workspace's. Writes nothing."""
    ensure_can(principal, Capability.VIEW)
    workspace_id = principal.workspace_id
    application = found(application_repository.get(db, workspace_id, application_id))
    integration = _github_integration(db, workspace_id)
    listed = _repository_listed(db, application, integration)
    items = [
        _github_app(integration),
        listed,
        _repository_id(application, listed),
        _setup_pull_request(
            setup_repository.get_for_application(db, workspace_id, application.id),
            deployed=deployment_repository.has_succeeded_for_application(
                db, workspace_id, application.id
            ),
        ),
        _first_release(db, application),
        _first_deployment(db, application),
        *(
            _health_url(db, environment)
            for environment in environment_repository.list_for_application(
                db, workspace_id, application.id
            )
        ),
    ]
    return ConnectionOut(
        application_id=application.id,
        complete=all(item.status is DONE for item in items),
        items=items,
    )
