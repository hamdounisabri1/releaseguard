"""``/system``: the installation's own health, for Admins."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.schemas.system import SystemStatusOut
from app.services import system_status_service
from app.services.auth_service import Principal

router = APIRouter(prefix="/system", tags=["system"], responses=UNAUTHORIZED_RESPONSE)

Admin = Annotated[Principal, Depends(require_capability(Capability.MANAGE_WORKSPACE))]


@router.get(
    "/status",
    summary="Worker, migrations, GitHub App, webhooks and AI status (Admin)",
    responses={403: {"model": ErrorResponse, "description": "Only an Admin (`forbidden`)."}},
    description="Read from what the worker and the database recorded; the API never calls "
    "GitHub. The worker is `down` when it has not reported for 60 seconds, and the response "
    "carries the command to start it. Never returns a secret value or a URL.",
)
def get_system_status(principal: Admin, db: DbSession, request: Request) -> SystemStatusOut:
    return system_status_service.system_status(
        db,
        principal,
        request.app.state.env_settings,
        datetime.now(UTC),
    )
