"""The dashboard summary (guide §9)."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.schemas.dashboard import DashboardSummaryOut
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.services import dashboard_service
from app.services.auth_service import Principal

router = APIRouter(prefix="/dashboard", tags=["dashboard"], responses=UNAUTHORIZED_RESPONSE)

Viewer = Annotated[Principal, Depends(require_capability(Capability.VIEW))]


@router.get(
    "/summary",
    response_model=DashboardSummaryOut,
    responses={422: {"model": ErrorResponse, "description": "Bad or reversed date range."}},
)
def get_summary(
    db: DbSession,
    principal: Viewer,
    created_from: Annotated[
        AwareDatetime | None,
        Query(alias="from", description="Created at or after. Default: 30 days before `to`."),
    ] = None,
    created_to: Annotated[
        AwareDatetime | None,
        Query(alias="to", description="Created before. Default: now."),
    ] = None,
) -> DashboardSummaryOut:
    """Counts, success rate, the application by environment matrix, recent activity, pending
    approvals, failures and dead background jobs of the caller's workspace.
    """
    return dashboard_service.summary(
        db,
        principal,
        created_from=created_from,
        created_to=created_to,
        now=datetime.now(UTC),
    )
