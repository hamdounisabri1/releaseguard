"""``/applications``: application CRUD and archive, each application's environments and
releases, and its setup pull request.
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.schemas.applications import ApplicationCreate, ApplicationOut, ApplicationUpdate
from app.schemas.common import Page
from app.schemas.connection import ConnectionOut
from app.schemas.environments import EnvironmentOut
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.schemas.releases import ReleaseOut
from app.schemas.setup_pull_requests import SetupPullRequestCreate, SetupPullRequestOut
from app.services import (
    application_service,
    connection_service,
    environment_service,
    release_service,
    setup_pr_service,
)
from app.services.auth_service import Principal

router = APIRouter(
    prefix="/applications",
    tags=["applications"],
    responses={
        **UNAUTHORIZED_RESPONSE,
        404: {"model": ErrorResponse, "description": "Not found (or in another workspace)."},
    },
)

Viewer = Annotated[Principal, Depends(require_capability(Capability.VIEW))]
Manager = Annotated[Principal, Depends(require_capability(Capability.MANAGE_APPLICATIONS))]
_CONFLICT: dict[int | str, dict[str, Any]] = {
    409: {"model": ErrorResponse, "description": "Repository taken, or archived."}
}


@router.get("", summary="List applications (archived ones only with include_archived=true)")
def list_applications(
    principal: Viewer,
    db: DbSession,
    include_archived: bool = False,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[ApplicationOut]:
    items, total = application_service.list_applications(
        db, principal, include_archived=include_archived, page=page, page_size=page_size
    )
    return Page[ApplicationOut](
        items=[ApplicationOut.model_validate(item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses=_CONFLICT,
    summary="Create an application with development, staging and production environments",
)
def create_application(
    body: ApplicationCreate, principal: Manager, db: DbSession
) -> ApplicationOut:
    return ApplicationOut.model_validate(
        application_service.create_application(db, principal, body)
    )


@router.get("/{application_id}", summary="One application (archived ones too)")
def get_application(application_id: uuid.UUID, principal: Viewer, db: DbSession) -> ApplicationOut:
    return ApplicationOut.model_validate(
        application_service.get_application(db, principal, application_id)
    )


@router.patch("/{application_id}", responses=_CONFLICT, summary="Edit an application")
def update_application(
    application_id: uuid.UUID, body: ApplicationUpdate, principal: Manager, db: DbSession
) -> ApplicationOut:
    return ApplicationOut.model_validate(
        application_service.update_application(db, principal, application_id, body)
    )


@router.post(
    "/{application_id}/archive",
    summary="Archive: hidden from lists, history kept (idempotent)",
)
def archive_application(
    application_id: uuid.UUID, principal: Manager, db: DbSession
) -> ApplicationOut:
    return ApplicationOut.model_validate(
        application_service.archive_application(db, principal, application_id)
    )


@router.get(
    "/{application_id}/environments",
    summary="The application's environments, in promotion order",
)
def list_environments(
    application_id: uuid.UUID, principal: Viewer, db: DbSession
) -> list[EnvironmentOut]:
    return [
        EnvironmentOut.model_validate(env)
        for env in environment_service.list_environments(db, principal, application_id)
    ]


@router.get("/{application_id}/releases", summary="An application's releases, newest first")
def list_releases(
    application_id: uuid.UUID,
    principal: Viewer,
    db: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[ReleaseOut]:
    items, total = release_service.list_releases(
        db, principal, application_id, page=page, page_size=page_size
    )
    return Page[ReleaseOut](
        items=[ReleaseOut.model_validate(item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/{application_id}/setup-pr",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        409: {
            "model": ErrorResponse,
            "description": "The application is archived (`application_archived`); the workspace "
            "has no active GitHub installation (`github_not_connected`); the application has no "
            "`repository_id` (`repository_id_required`) or its owner isn't the installation's "
            "account (`repository_not_in_installation`); or the files can't be generated from "
            "the configuration (`setup_not_renderable`, with `details.field` and "
            "`details.code`).",
        }
    },
    summary="Open (or update) the setup pull request (Admin, Developer)",
    description="Checks the setup files render, records the request and queues the worker job "
    "that opens a pull request from `releaseguard/setup` into the repository's default branch "
    "with `.github/workflows/deploy.yml` (a retry updates the same pull request). Never writes "
    "to the default branch. While a request is still `requested`, another call with the same "
    "`deploy_method` returns it without queueing a second job; another method supersedes it. "
    "Each request force-updates `releaseguard/setup` from the default branch, so commits pushed "
    "to that branch are replaced: edit `deploy.yml` after merging.",
)
def request_setup_pr(
    application_id: uuid.UUID,
    principal: Manager,
    db: DbSession,
    request: Request,
    body: SetupPullRequestCreate | None = None,
) -> SetupPullRequestOut:
    return SetupPullRequestOut.model_validate(
        setup_pr_service.request_setup_pr(
            db,
            principal,
            application_id,
            body or SetupPullRequestCreate(),
            request.app.state.settings,
        )
    )


@router.get(
    "/{application_id}/setup-pr",
    summary="The application's setup pull request (404 when none was requested)",
)
def get_setup_pr(
    application_id: uuid.UUID, principal: Viewer, db: DbSession
) -> SetupPullRequestOut:
    return SetupPullRequestOut.model_validate(
        setup_pr_service.get_setup_pr(db, principal, application_id)
    )


@router.get(
    "/{application_id}/connection",
    summary="The connection checklist: how far the application is from connected",
    description="Six items in order (GitHub App, repository listed, repository id, setup pull "
    "request, first release, first successful deployment), each `done`, `pending` or `failed` "
    "with a `fix_hint` and a link into `docs/CONNECT_YOUR_REPOSITORY.md`. Built only from "
    "stored data (the worker keeps the setup pull request's merged state fresh), so it never "
    "calls GitHub.",
)
def get_connection(application_id: uuid.UUID, principal: Viewer, db: DbSession) -> ConnectionOut:
    return connection_service.get_connection(db, principal, application_id)
