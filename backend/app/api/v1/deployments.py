"""``/deployments``: request a deployment of a release to an environment (SCRUM-46), and its
history, details and state timeline (SCRUM-49).

Approval-gated environments create the deployment Awaiting approval; reviewers decide it with
``POST /{id}/decisions`` (SCRUM-55). ``Idempotency-Key`` and cancel arrive with SCRUM-57.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.models.enums import DeploymentStatus, EnvironmentType
from app.schemas.approvals import ApprovalDecisionOut, DecisionCreate, DecisionResult
from app.schemas.common import Page
from app.schemas.deployments import (
    DeploymentCreate,
    DeploymentEventOut,
    DeploymentItem,
    DeploymentOut,
)
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.services import approval_service, deployment_service
from app.services.auth_service import Principal

router = APIRouter(prefix="/deployments", tags=["deployments"], responses=UNAUTHORIZED_RESPONSE)

Viewer = Annotated[Principal, Depends(require_capability(Capability.VIEW))]
Requester = Annotated[Principal, Depends(require_capability(Capability.REQUEST_DEPLOYMENTS))]
Decider = Annotated[Principal, Depends(require_capability(Capability.DECIDE_APPROVALS))]


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        403: {"model": ErrorResponse, "description": "Role can't request deployments."},
        404: {"model": ErrorResponse, "description": "Release or environment not found."},
        409: {
            "model": ErrorResponse,
            "description": "Another deployment is active in the environment "
            "(`environment_busy`), or the application is archived.",
        },
        422: {
            "model": ErrorResponse,
            "description": "Environment of another application (`environment_mismatch`), no "
            "succeeded deployment where it promotes from (`promotion_required`).",
        },
    },
    summary="Request a deployment (Admin/Developer): queued, or awaiting approval when the "
    "environment's policy asks for it",
)
def request_deployment(
    body: DeploymentCreate, principal: Requester, db: DbSession
) -> DeploymentOut:
    return DeploymentOut.model_validate(deployment_service.request_deployment(db, principal, body))


_NOT_FOUND: dict[int | str, dict[str, object]] = {
    404: {"model": ErrorResponse, "description": "Not found (or in another workspace)."}
}


def _item(row: deployment_service.DeploymentRow) -> DeploymentItem:
    return DeploymentItem(
        **DeploymentOut.model_validate(row.deployment).model_dump(),
        application_id=row.application_id,
        application_name=row.application_name,
        environment_type=EnvironmentType(row.environment_type),
        release_version=row.release_version,
    )


@router.post(
    "/{deployment_id}/decisions",
    status_code=status.HTTP_201_CREATED,
    responses={
        403: {
            "model": ErrorResponse,
            "description": "Role can't decide (`forbidden`), or approving your own request "
            "under `block_self_approval` (`self_approval_blocked`).",
        },
        404: {"model": ErrorResponse, "description": "Not found (or in another workspace)."},
        409: {
            "model": ErrorResponse,
            "description": "Expired (`approval_expired`), not awaiting approval "
            "(`not_awaiting_approval`), the application archived since the request "
            "(`application_archived`), the environment changed since the request "
            "(`approval_stale`), already decided by you (`already_decided`), or another "
            "deployment is active in the environment (`environment_busy`).",
        },
        422: {
            "model": ErrorResponse,
            "description": "The policy requires a comment (`comment_required`).",
        },
    },
    summary="Approve or reject a request awaiting approval (Admin/Reviewer)",
)
def decide_deployment(
    deployment_id: uuid.UUID, body: DecisionCreate, principal: Decider, db: DbSession
) -> DecisionResult:
    decision, deployment = approval_service.decide(db, principal, deployment_id, body)
    return DecisionResult(
        decision=ApprovalDecisionOut.model_validate(decision),
        deployment=DeploymentOut.model_validate(deployment),
    )


@router.get("", summary="Deployment history, newest first, with optional filters")
def list_deployments(
    principal: Viewer,
    db: DbSession,
    application_id: uuid.UUID | None = None,
    environment_id: uuid.UUID | None = None,
    release_id: uuid.UUID | None = None,
    status: DeploymentStatus | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[DeploymentItem]:
    rows, total = deployment_service.list_deployments(
        db,
        principal,
        application_id=application_id,
        environment_id=environment_id,
        release_id=release_id,
        status=status,
        page=page,
        page_size=page_size,
    )
    return Page[DeploymentItem](
        items=[_item(row) for row in rows], total=total, page=page, page_size=page_size
    )


@router.get("/{deployment_id}", responses=_NOT_FOUND, summary="One deployment")
def get_deployment(deployment_id: uuid.UUID, principal: Viewer, db: DbSession) -> DeploymentItem:
    return _item(deployment_service.get_deployment(db, principal, deployment_id))


@router.get(
    "/{deployment_id}/events",
    responses=_NOT_FOUND,
    summary="The deployment's state timeline, oldest first",
)
def list_deployment_events(
    deployment_id: uuid.UUID, principal: Viewer, db: DbSession
) -> list[DeploymentEventOut]:
    return [
        DeploymentEventOut(
            **{
                field: getattr(event, field)
                for field in DeploymentEventOut.model_fields
                if field != "actor_name"
            },
            actor_name=actor_name,
        )
        for event, actor_name in deployment_service.list_events(db, principal, deployment_id)
    ]
