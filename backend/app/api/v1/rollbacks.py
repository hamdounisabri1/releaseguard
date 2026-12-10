"""Rollbacks (SCRUM-71): the releases an environment can go back to, and the request that
queues a rollback. A rollback is a new deployment (``operation_type=rollback``) that replaces the
environment's current one; it is dispatched through the same workflow as any deployment.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.schemas.deployments import DeploymentOut, RollbackCandidatesOut, RollbackCreate
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.services import rollback_service
from app.services.auth_service import Principal

router = APIRouter(tags=["rollbacks"], responses=UNAUTHORIZED_RESPONSE)

Viewer = Annotated[Principal, Depends(require_capability(Capability.VIEW))]
Roller = Annotated[Principal, Depends(require_capability(Capability.INITIATE_ROLLBACKS))]


@router.get(
    "/environments/{environment_id}/rollback-candidates",
    responses={
        404: {"model": ErrorResponse, "description": "Not found (or in another workspace)."}
    },
    summary="Releases an environment can be rolled back to",
    description="Releases with a succeeded deployment in this environment, except the current "
    "one, newest success first (at most 50). `current` is the environment's current deployment "
    "(null when it has none). An empty list is a normal answer.",
)
def list_rollback_candidates(
    environment_id: uuid.UUID, principal: Viewer, db: DbSession
) -> RollbackCandidatesOut:
    return rollback_service.list_candidates(db, principal, environment_id)


@router.post(
    "/rollbacks",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        403: {"model": ErrorResponse, "description": "Role can't initiate rollbacks."},
        404: {"model": ErrorResponse, "description": "Release or environment not found."},
        409: {
            "model": ErrorResponse,
            "description": "Another deployment is active in the environment "
            "(`environment_busy`), the application is archived (`application_archived`), or a "
            "rollback of the environment already awaits approval (`rollback_pending`).",
        },
        422: {
            "model": ErrorResponse,
            "description": "Environment of another application (`environment_mismatch`), no "
            "current deployment (`nothing_to_roll_back`), or a release that isn't the current "
            "one and has no succeeded deployment here (`rollback_target_ineligible`, "
            "`details.reason` is `current` or `not_succeeded_here`).",
        },
    },
    summary="Roll an environment back to an earlier release (Admin/Developer)",
    description="Creates a new deployment (`operation_type` `rollback`, "
    "`rollback_of_deployment_id` the environment's current deployment): queued, or awaiting "
    "approval when the environment's policy has `rollback_requires_approval`. The deployment "
    "it replaces is never modified. `reason` is required.",
)
def request_rollback(body: RollbackCreate, principal: Roller, db: DbSession) -> DeploymentOut:
    return DeploymentOut.model_validate(rollback_service.request_rollback(db, principal, body))
