"""``/approvals``: the inbox of requests waiting for a decision (SCRUM-55). Deciding is
``POST /deployments/{id}/decisions``.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.schemas.approvals import ApprovalItem, ApprovalStatusFilter
from app.schemas.common import Page
from app.schemas.errors import UNAUTHORIZED_RESPONSE
from app.services import approval_service
from app.services.auth_service import Principal

router = APIRouter(prefix="/approvals", tags=["approvals"], responses=UNAUTHORIZED_RESPONSE)

Viewer = Annotated[Principal, Depends(require_capability(Capability.VIEW))]


@router.get("", summary="Requests waiting for a decision, oldest first")
def list_approvals(
    principal: Viewer,
    db: DbSession,
    status: ApprovalStatusFilter = ApprovalStatusFilter.PENDING,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[ApprovalItem]:
    items, total = approval_service.list_pending(db, principal, page=page, page_size=page_size)
    return Page[ApprovalItem](items=items, total=total, page=page, page_size=page_size)
