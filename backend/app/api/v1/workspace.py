"""``/workspace``: read the caller's workspace; Admins change its settings."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.schemas.workspace import WorkspaceDetailOut, WorkspaceSettingsUpdate
from app.services import workspace_service
from app.services.auth_service import Principal

router = APIRouter(prefix="/workspace", tags=["workspace"], responses={**UNAUTHORIZED_RESPONSE})

Viewer = Annotated[Principal, Depends(require_capability(Capability.VIEW))]
Manager = Annotated[Principal, Depends(require_capability(Capability.MANAGE_WORKSPACE))]


@router.get("", summary="The caller's workspace and its settings")
def get_workspace(principal: Viewer, db: DbSession) -> WorkspaceDetailOut:
    return workspace_service.get_workspace(db, principal)


@router.patch(
    "/settings",
    summary="Change workspace settings (Admin)",
    responses={
        403: {
            "model": ErrorResponse,
            "description": "Only an Admin changes settings (`forbidden`).",
        },
        422: {"model": ErrorResponse, "description": "A null or an unknown field."},
    },
    description="Only the fields sent change. `block_self_approval` refuses an approval from "
    "the person who requested the deployment. An unknown field or a null is a 422. A change "
    "writes the audit entry `workspace.settings_updated`.",
)
def update_settings(
    body: WorkspaceSettingsUpdate, principal: Manager, db: DbSession
) -> WorkspaceDetailOut:
    return workspace_service.update_settings(db, principal, body)
