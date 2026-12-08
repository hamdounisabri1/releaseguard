"""Audit log rows: insert and read only (the table is append-only)."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AuditLog, User


@dataclass(frozen=True, slots=True)
class AuditFilter:
    target_type: str | None = None
    target_id: uuid.UUID | None = None
    actor_id: uuid.UUID | None = None


def add(db: Session, workspace_id: uuid.UUID, row: AuditLog) -> AuditLog:
    if row.workspace_id != workspace_id:
        raise ValueError("audit row belongs to another workspace")
    db.add(row)
    db.flush()
    return row


def list_for_target(
    db: Session, workspace_id: uuid.UUID, target_type: str, target_id: uuid.UUID
) -> Sequence[AuditLog]:
    statement = (
        select(AuditLog)
        .where(
            AuditLog.workspace_id == workspace_id,
            AuditLog.target_type == target_type,
            AuditLog.target_id == target_id,
        )
        .order_by(AuditLog.created_at.desc(), AuditLog.id)
    )
    return db.scalars(statement).all()


def list_page(
    db: Session, workspace_id: uuid.UUID, filters: AuditFilter, *, offset: int, limit: int
) -> tuple[list[tuple[AuditLog, str | None]], int]:
    """One page of the workspace's entries, newest first, with each user actor's display name,
    plus the total count. A filter naming another workspace's target or user matches nothing.
    """
    query = select(AuditLog).where(AuditLog.workspace_id == workspace_id)
    if filters.target_type is not None:
        query = query.where(AuditLog.target_type == filters.target_type)
    if filters.target_id is not None:
        query = query.where(AuditLog.target_id == filters.target_id)
    if filters.actor_id is not None:
        query = query.where(AuditLog.actor_id == filters.actor_id)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(
        query.add_columns(User.display_name)
        .outerjoin(User, User.id == AuditLog.actor_id)
        .order_by(AuditLog.created_at.desc(), AuditLog.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return [(entry, actor_name) for entry, actor_name in rows], total
