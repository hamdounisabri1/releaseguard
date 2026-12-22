"""``/deployments``: request a deployment of a release to an environment (SCRUM-46), and its
history, details and state timeline (SCRUM-49).

Approval-gated environments create the deployment Awaiting approval; reviewers decide it with
``POST /{id}/decisions`` (SCRUM-55). ``POST`` honors an ``Idempotency-Key`` header (a replay
returns the original deployment), and ``POST /{id}/cancel`` withdraws a request before dispatch
(SCRUM-57).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, status
from pydantic import AwareDatetime

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.models.enums import DeploymentStatus, EnvironmentType
from app.schemas.ai import AIAnalysisOut
from app.schemas.approvals import ApprovalDecisionOut, DecisionCreate, DecisionResult
from app.schemas.common import Page
from app.schemas.deployments import (
    DeploymentCreate,
    DeploymentEventOut,
    DeploymentItem,
    DeploymentOut,
)
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.services import ai_analysis_service, approval_service, deployment_service
from app.services.auth_service import Principal

router = APIRouter(prefix="/deployments", tags=["deployments"], responses=UNAUTHORIZED_RESPONSE)

Viewer = Annotated[Principal, Depends(require_capability(Capability.VIEW))]
Requester = Annotated[Principal, Depends(require_capability(Capability.REQUEST_DEPLOYMENTS))]
Decider = Annotated[Principal, Depends(require_capability(Capability.DECIDE_APPROVALS))]
AIRequester = Annotated[Principal, Depends(require_capability(Capability.REQUEST_AI_ANALYSIS))]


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
            "succeeded deployment where it promotes from (`promotion_required`), or the "
            "`Idempotency-Key` was used for another request (`idempotency_key_reused`).",
        },
    },
    summary="Request a deployment (Admin/Developer): queued, or awaiting approval when the "
    "environment's policy asks for it",
)
def request_deployment(
    body: DeploymentCreate,
    principal: Requester,
    db: DbSession,
    idempotency_key: Annotated[
        str | None,
        Header(
            alias="Idempotency-Key",
            min_length=1,
            max_length=255,
            pattern=r"^[\x21-\x7e]+$",
            description="Visible ASCII, 1-255 characters. The same key with the same request "
            "returns the deployment it created; with another one it is a 422.",
        ),
    ] = None,
) -> DeploymentOut:
    return DeploymentOut.model_validate(
        deployment_service.request_deployment(db, principal, body, idempotency_key=idempotency_key)
    )


@router.post(
    "/{deployment_id}/cancel",
    responses={
        403: {
            "model": ErrorResponse,
            "description": "Role can't request deployments, or a Developer who isn't the "
            "requester (`not_requester`).",
        },
        404: {"model": ErrorResponse, "description": "Not found (or in another workspace)."},
        409: {
            "model": ErrorResponse,
            "description": "Not cancellable (`not_cancellable`): past Awaiting approval and "
            "Queued, the approval already expired (`details.status` is `expired`), or the "
            "dispatch job already started (`details.status` is `dispatch_started`).",
        },
    },
    summary="Cancel a request that hasn't been dispatched (its requester or an Admin)",
)
def cancel_deployment(
    deployment_id: uuid.UUID, principal: Requester, db: DbSession
) -> DeploymentOut:
    return DeploymentOut.model_validate(
        deployment_service.cancel_deployment(db, principal, deployment_id)
    )


_NOT_FOUND: dict[int | str, dict[str, object]] = {
    404: {"model": ErrorResponse, "description": "Not found (or in another workspace)."}
}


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


@router.get(
    "",
    responses={
        422: {
            "model": ErrorResponse,
            "description": "An invalid filter value, or `from` not before `to` "
            "(`invalid_date_range`).",
        }
    },
    summary="Deployment history, newest first, with optional filters",
)
def list_deployments(
    principal: Viewer,
    db: DbSession,
    application_id: uuid.UUID | None = None,
    environment_id: uuid.UUID | None = None,
    release_id: uuid.UUID | None = None,
    status: DeploymentStatus | None = None,
    rollback_of_deployment_id: uuid.UUID | None = None,
    environment_type: EnvironmentType | None = None,
    actor: Annotated[uuid.UUID | None, Query(description="Who requested it.")] = None,
    created_from: Annotated[
        AwareDatetime | None, Query(alias="from", description="Created at or after.")
    ] = None,
    created_to: Annotated[
        AwareDatetime | None, Query(alias="to", description="Created before.")
    ] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[DeploymentItem]:
    filters = deployment_service.DeploymentFilter(
        application_id=application_id,
        environment_id=environment_id,
        release_id=release_id,
        status=status,
        rollback_of_deployment_id=rollback_of_deployment_id,
        environment_type=environment_type.value if environment_type else None,
        actor_id=actor,
        created_from=created_from,
        created_to=created_to,
    )
    rows, total = deployment_service.list_deployments(
        db, principal, filters, page=page, page_size=page_size
    )
    items = [deployment_service.deployment_item(row) for row in rows]
    return Page[DeploymentItem](items=items, total=total, page=page, page_size=page_size)


@router.get("/{deployment_id}", responses=_NOT_FOUND, summary="One deployment")
def get_deployment(deployment_id: uuid.UUID, principal: Viewer, db: DbSession) -> DeploymentItem:
    return deployment_service.deployment_item(
        deployment_service.get_deployment(db, principal, deployment_id)
    )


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


@router.get(
    "/{deployment_id}/ai-analysis",
    responses=_NOT_FOUND,
    summary="The deployment's newest AI failure report, and whether one is being made",
)
def get_ai_analysis(deployment_id: uuid.UUID, principal: Viewer, db: DbSession) -> AIAnalysisOut:
    """`report` is null until the first analysis is written. It is an AI-generated hypothesis,
    read-only: it never changes the deployment."""
    return ai_analysis_service.get_analysis(db, principal, deployment_id)


@router.post(
    "/{deployment_id}/ai-analysis",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        403: {
            "model": ErrorResponse,
            "description": "Viewers can't request an analysis.",
        },
        404: {"model": ErrorResponse, "description": "Not found (or in another workspace)."},
        409: {
            "model": ErrorResponse,
            "description": "`ai_disabled` (no AI provider configured) or "
            "`analysis_not_applicable` (not Failed or Unhealthy; `details.status`).",
        },
    },
    summary="Ask for a new AI failure analysis (Admin, Developer, Reviewer)",
)
def request_ai_analysis(
    deployment_id: uuid.UUID, principal: AIRequester, db: DbSession
) -> AIAnalysisOut:
    """Queues one analysis job and answers 202 at once; poll the GET for the report. While a job
    is waiting or running no second one is queued and the current state is returned."""
    return ai_analysis_service.request_analysis(db, principal, deployment_id)
