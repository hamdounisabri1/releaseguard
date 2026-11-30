"""``/deployments``: request a deployment of a release to an environment (SCRUM-46).

History, details and the timeline (``GET``) arrive with SCRUM-49; ``Idempotency-Key`` and cancel
with SCRUM-57; approval-gated environments with SCRUM-55.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.schemas.deployments import DeploymentCreate, DeploymentOut
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.services import deployment_service
from app.services.auth_service import Principal

router = APIRouter(prefix="/deployments", tags=["deployments"], responses=UNAUTHORIZED_RESPONSE)

Requester = Annotated[Principal, Depends(require_capability(Capability.REQUEST_DEPLOYMENTS))]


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
            "environment needs approval (`approval_required`, until Sprint 3).",
        },
    },
    summary="Request a deployment (Admin/Developer); queued, the worker dispatches deploy.yml",
)
def request_deployment(
    body: DeploymentCreate, principal: Requester, db: DbSession
) -> DeploymentOut:
    return DeploymentOut.model_validate(deployment_service.request_deployment(db, principal, body))
