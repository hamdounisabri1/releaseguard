"""``/releases``: registration from CI (GitHub OIDC, no session), manual registration, and one
release's details (an application's list is ``GET /applications/{id}/releases``)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.api.deps import CiClaims, DbSession, require_capability
from app.core.permissions import Capability
from app.schemas.ai import ReleaseNotesViewOut
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.schemas.releases import ReleaseCiCreate, ReleaseCreate, ReleaseOut
from app.services import release_notes_service, release_service
from app.services.auth_service import Principal

router = APIRouter(prefix="/releases", tags=["releases"])

Viewer = Annotated[Principal, Depends(require_capability(Capability.VIEW))]
Registrar = Annotated[Principal, Depends(require_capability(Capability.REGISTER_RELEASES))]


@router.post(
    "/ci",
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"model": ReleaseOut, "description": "Replay: this version and build exist already."},
        401: {"model": ErrorResponse, "description": "Missing, invalid or expired OIDC token."},
        403: {
            "model": ErrorResponse,
            "description": "The token's repository, workflow, ref, event, branch, SHA or run "
            "doesn't match a registered application (`oidc_binding_mismatch`).",
        },
        409: {
            "model": ErrorResponse,
            "description": "The version exists with another build, or the run registered "
            "another version already (`release_version_exists`); the repository is bound in "
            "more than one workspace (`repository_ambiguous`).",
        },
        503: {"model": ErrorResponse, "description": "GitHub's OIDC keys are unreachable."},
    },
    summary="Register a release from CI with a GitHub Actions OIDC token (ADR-0006)",
)
def register_ci_release(
    body: ReleaseCiCreate, claims: CiClaims, db: DbSession, response: Response
) -> ReleaseOut:
    release, created = release_service.register_ci_release(db, claims, body)
    if not created:
        response.status_code = status.HTTP_200_OK
    return ReleaseOut.model_validate(release)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses={
        **UNAUTHORIZED_RESPONSE,
        404: {"model": ErrorResponse, "description": "No such application in this workspace."},
        409: {"model": ErrorResponse, "description": "Version exists, or application archived."},
    },
    summary="Register a release manually (Admin/Developer fallback)",
)
def register_release(body: ReleaseCreate, principal: Registrar, db: DbSession) -> ReleaseOut:
    return ReleaseOut.model_validate(release_service.register_manual_release(db, principal, body))


@router.get(
    "/{release_id}",
    responses={
        **UNAUTHORIZED_RESPONSE,
        404: {"model": ErrorResponse, "description": "Not found (or in another workspace)."},
    },
    summary="One release",
)
def get_release(release_id: uuid.UUID, principal: Viewer, db: DbSession) -> ReleaseOut:
    return ReleaseOut.model_validate(release_service.get_release(db, principal, release_id))


@router.get(
    "/{release_id}/release-notes",
    responses={
        **UNAUTHORIZED_RESPONSE,
        404: {"model": ErrorResponse, "description": "Not found (or in another workspace)."},
    },
    summary="The release's newest AI release-notes draft, and whether one is being made",
)
def get_release_notes(
    release_id: uuid.UUID, principal: Viewer, db: DbSession
) -> ReleaseNotesViewOut:
    """`notes` is null until the first draft is written. It is AI-generated and read-only: it
    never replaces the notes CI sent with the release."""
    return release_notes_service.get_release_notes(db, principal, release_id)


@router.post(
    "/{release_id}/release-notes",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **UNAUTHORIZED_RESPONSE,
        403: {
            "model": ErrorResponse,
            "description": "Only Admins and Developers can ask for release notes.",
        },
        404: {"model": ErrorResponse, "description": "Not found (or in another workspace)."},
        409: {
            "model": ErrorResponse,
            "description": "`ai_disabled`: no AI provider is configured.",
        },
    },
    summary="Ask for AI release notes (Admin, Developer)",
)
def request_release_notes(
    release_id: uuid.UUID, principal: Registrar, db: DbSession
) -> ReleaseNotesViewOut:
    """Queues one release-notes job and answers 202 at once; poll the GET for the draft. While
    a job is waiting or running no second one is queued and the current state is returned."""
    return release_notes_service.request_release_notes(db, principal, release_id)
