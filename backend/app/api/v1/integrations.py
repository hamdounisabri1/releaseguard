"""``/integrations``: link the GitHub App installation to the workspace, list, disconnect."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.schemas.common import Page
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.schemas.github_app_manifest import (
    GitHubAppStatusOut,
    ManifestCallback,
    ManifestStart,
    ManifestStartOut,
    RegistrationOut,
)
from app.schemas.integrations import (
    GitHubInstallCallback,
    GitHubInstallStartOut,
    GitHubInstallUrlOut,
    InstallationRepositoryOut,
    IntegrationOut,
    RepositoryRefreshOut,
)
from app.services import github_app_manifest_service, integration_service
from app.services.auth_service import Principal

router = APIRouter(prefix="/integrations", tags=["integrations"], responses=UNAUTHORIZED_RESPONSE)

Admin = Annotated[Principal, Depends(require_capability(Capability.MANAGE_GITHUB_INTEGRATION))]
Manager = Annotated[Principal, Depends(require_capability(Capability.MANAGE_APPLICATIONS))]
_NOT_CONNECTED: dict[int | str, dict[str, Any]] = {
    409: {
        "model": ErrorResponse,
        "description": "The workspace has no active GitHub installation (`github_not_connected`).",
    }
}


@router.get("", summary="The workspace's integrations, newest first (Admin)")
def list_integrations(principal: Admin, db: DbSession) -> list[IntegrationOut]:
    return [
        IntegrationOut.model_validate(item)
        for item in integration_service.list_integrations(db, principal)
    ]


@router.get(
    "/github/install-url",
    summary="Where to install the GitHub App (Admin); null when GITHUB_APP_SLUG is unset",
)
def github_install_url(principal: Admin, request: Request) -> GitHubInstallUrlOut:
    slug = request.app.state.settings.github_app_slug
    return GitHubInstallUrlOut(url=integration_service.github_install_url(principal, slug))


@router.get(
    "/github/app",
    summary="Whether the GitHub App can be created from here, and the last attempt (Admin)",
    description="`available` is true when no App is configured (neither the environment nor "
    "the encrypted store) and `SECRETS_ENCRYPTION_KEY` is set. Never returns a credential, "
    "the manifest code or the state.",
)
def github_app_status(principal: Admin, db: DbSession, request: Request) -> GitHubAppStatusOut:
    available, source, latest = github_app_manifest_service.status(
        db, principal, request.app.state.env_settings
    )
    return GitHubAppStatusOut(
        available=available,
        source=source,
        registration=RegistrationOut.model_validate(latest, from_attributes=True)
        if latest
        else None,
    )


@router.post(
    "/github/app/manifest",
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {
            "model": ErrorResponse,
            "description": "An App is already configured (`github_app_configured`), "
            "`SECRETS_ENCRYPTION_KEY` is unset (`secrets_key_missing`) or a registration is "
            "being completed (`github_app_conversion_in_progress`).",
        }
    },
    summary="Start creating the GitHub App from a manifest (Admin)",
    description="Returns the manifest, a single-use `state` bound to this session (10 minutes) "
    "and the GitHub URL the page posts the manifest to. Writes no GitHub state itself.",
)
def start_github_app_manifest(
    principal: Admin, db: DbSession, request: Request, body: ManifestStart | None = None
) -> ManifestStartOut:
    manifest, state, post_url, expires_at = github_app_manifest_service.start(
        db, principal, request.app.state.env_settings, body.organization if body else None
    )
    return ManifestStartOut(
        manifest=manifest, state=state, post_url=post_url, expires_at=expires_at
    )


@router.post(
    "/github/app/callback",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        403: {
            "model": ErrorResponse,
            "description": "The state is missing, expired, used already or another session's "
            "(`invalid_manifest_state`); nothing is written.",
        },
        409: {
            "model": ErrorResponse,
            "description": "An App is configured meanwhile (`github_app_configured`) or a "
            "registration is being completed (`github_app_conversion_in_progress`).",
        },
    },
    summary="Hand GitHub's manifest code to the worker (Admin)",
    description="Claims the state first, then queues the conversion; the worker exchanges the "
    "code and stores the App's credentials. Poll `GET /integrations/github/app`.",
)
def github_app_callback(
    body: ManifestCallback, principal: Admin, db: DbSession, request: Request
) -> Response:
    github_app_manifest_service.complete_callback(
        db, principal, request.app.state.env_settings, body.code, body.state
    )
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.get(
    "/github/repositories",
    responses=_NOT_CONNECTED,
    summary="The repositories the installation can access, as last synced (Admin, Developer)",
    description="Read from the database only; the worker keeps it fresh (after Connect, on "
    "`POST /integrations/github/repositories/refresh`, and when the Admin changes the "
    "installation's repository access). `application_id` is the active application already "
    "bound to the repository, so the picker can mark it taken.",
)
def list_github_repositories(
    principal: Manager,
    db: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> Page[InstallationRepositoryOut]:
    rows, total = integration_service.list_repositories(
        db, principal, page=page, page_size=page_size
    )
    return Page[InstallationRepositoryOut](
        items=[InstallationRepositoryOut.from_row(row, app_id) for row, app_id in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/github/repositories/refresh",
    status_code=status.HTTP_202_ACCEPTED,
    responses=_NOT_CONNECTED,
    summary="List the installation's repositories again (Admin, Developer)",
    description="Queues a `github.sync_repositories` job and returns at once; the list changes "
    "when the worker has run it. Repeated calls queue one job while it waits "
    "(`queued: false`).",
)
def refresh_github_repositories(principal: Manager, db: DbSession) -> RepositoryRefreshOut:
    return RepositoryRefreshOut(queued=integration_service.request_repository_sync(db, principal))


@router.post(
    "/github/install-state",
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {
            "model": ErrorResponse,
            "description": "`GITHUB_APP_SLUG`, `GITHUB_APP_CLIENT_ID` or "
            "`GITHUB_APP_CLIENT_SECRET` isn't set (`github_app_not_configured`; "
            "`details.missing` names the unset ones, never their values).",
        }
    },
    summary="Start Connect (Admin): the install link with a fresh single-use state for this "
    "session",
)
def start_github_install(
    principal: Admin, db: DbSession, request: Request
) -> GitHubInstallStartOut:
    settings = request.app.state.settings
    url, expires_at = integration_service.start_github_install(
        db,
        principal,
        settings.github_app_slug,
        missing_settings=settings.missing_github_connect_settings,
    )
    return GitHubInstallStartOut(url=url, expires_at=expires_at)


@router.post(
    "/github/callback",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        200: {
            "model": IntegrationOut,
            "description": "Already linked to this workspace. If it is active (GitHub's "
            "`setup_action=update` redirect), a repository sync is queued.",
        },
        403: {
            "model": ErrorResponse,
            "description": "Not an Admin, or `state` isn't this session's unexpired, unused "
            "install state (`invalid_install_state`); nothing is written.",
        },
        409: {
            "model": ErrorResponse,
            "description": "Linked elsewhere (`installation_unavailable`), or the workspace "
            "already has another one (`integration_exists`).",
        },
    },
    summary="Link a GitHub App installation (Admin); the worker checks with GitHub that the "
    "Admin can access it",
)
def github_install_callback(
    body: GitHubInstallCallback, principal: Admin, db: DbSession, response: Response
) -> IntegrationOut:
    integration, created = integration_service.connect_github(db, principal, body)
    if not created:
        response.status_code = status.HTTP_200_OK
    return IntegrationOut.model_validate(integration)


@router.delete(
    "/{integration_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        404: {"model": ErrorResponse, "description": "Not found (or in another workspace)."}
    },
    summary="Disconnect: dispatches stop at once; the record stays as history (idempotent)",
)
def disconnect_integration(integration_id: uuid.UUID, principal: Admin, db: DbSession) -> None:
    integration_service.disconnect(db, principal, integration_id)
