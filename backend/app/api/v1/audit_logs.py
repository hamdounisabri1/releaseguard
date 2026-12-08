"""``/audit-logs``: the workspace's audit trail, read only (SCRUM-58)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.models.enums import ActorType
from app.schemas.audit import AuditLogOut
from app.schemas.common import Page
from app.schemas.errors import UNAUTHORIZED_RESPONSE
from app.services import audit_log_service
from app.services.auth_service import Principal

router = APIRouter(prefix="/audit-logs", tags=["audit"], responses=UNAUTHORIZED_RESPONSE)

Viewer = Annotated[Principal, Depends(require_capability(Capability.VIEW))]


@router.get("", summary="The audit trail, newest first, with optional filters")
def list_audit_logs(
    principal: Viewer,
    db: DbSession,
    target_type: Annotated[str | None, Query(max_length=50)] = None,
    target_id: uuid.UUID | None = None,
    actor: Annotated[uuid.UUID | None, Query(description="A user's id.")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> Page[AuditLogOut]:
    rows, total = audit_log_service.list_audit_logs(
        db,
        principal,
        target_type=target_type,
        target_id=target_id,
        actor_id=actor,
        page=page,
        page_size=page_size,
    )
    items = [
        AuditLogOut(
            id=entry.id,
            actor_type=ActorType(entry.actor_type),
            actor_id=entry.actor_id,
            actor_name=actor_name,
            action=entry.action,
            target_type=entry.target_type,
            target_id=entry.target_id,
            details=entry.details_json,
            request_id=entry.request_id,
            created_at=entry.created_at,
        )
        for entry, actor_name in rows
    ]
    return Page[AuditLogOut](items=items, total=total, page=page, page_size=page_size)
