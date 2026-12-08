"""Reading the audit trail (``GET /audit-logs``). Writing it is ``services/audit.py``."""

import uuid

from sqlalchemy.orm import Session

from app.core.permissions import Capability
from app.models import AuditLog
from app.repositories import audit as audit_repository
from app.services.auth_service import Principal
from app.services.authz import ensure_can


def list_audit_logs(
    db: Session,
    principal: Principal,
    *,
    target_type: str | None = None,
    target_id: uuid.UUID | None = None,
    actor_id: uuid.UUID | None = None,
    page: int,
    page_size: int,
) -> tuple[list[tuple[AuditLog, str | None]], int]:
    """The caller's workspace's entries, newest first, with each actor's name. A target or actor
    of another workspace matches nothing (an empty page, never a 404 that confirms it exists).
    """
    ensure_can(principal, Capability.VIEW)
    filters = audit_repository.AuditFilter(target_type, target_id, actor_id)
    return audit_repository.list_page(
        db, principal.workspace_id, filters, offset=(page - 1) * page_size, limit=page_size
    )
