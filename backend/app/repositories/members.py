"""Workspace memberships with their users, always scoped to one workspace (SCRUM-146)."""

import uuid

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import User, Workspace, WorkspaceMember
from app.models.enums import MembershipStatus, UserStatus


def list_page(
    db: Session, workspace_id: uuid.UUID, *, offset: int, limit: int
) -> tuple[list[tuple[WorkspaceMember, User]], int]:
    """One page of the workspace's members, oldest first, plus the total count."""
    total = db.scalar(
        select(func.count())
        .select_from(WorkspaceMember)
        .where(WorkspaceMember.workspace_id == workspace_id)
    )
    rows = db.execute(
        select(WorkspaceMember, User)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == workspace_id)
        .order_by(WorkspaceMember.joined_at, WorkspaceMember.user_id)
        .offset(offset)
        .limit(limit)
    ).all()
    return [(membership, user) for membership, user in rows], total or 0


def lock_workspace(db: Session, workspace_id: uuid.UUID) -> None:
    """Serialize membership changes of one workspace until the transaction ends.

    ``FOR NO KEY UPDATE``, so inserts that reference the workspace don't block.
    """
    db.execute(
        select(Workspace.id).where(Workspace.id == workspace_id).with_for_update(key_share=True)
    )


def get(
    db: Session, workspace_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[WorkspaceMember, User] | None:
    """A member, whatever their status."""
    row = db.execute(
        select(WorkspaceMember, User)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id)
        # The caller's own row is already in the session: re-read it under the lock.
        .execution_options(populate_existing=True)
    ).one_or_none()
    return None if row is None else (row[0], row[1])


def count_active_admins(db: Session, workspace_id: uuid.UUID) -> int:
    """Admins who can still act: the membership and the user are both active."""
    count = db.scalar(
        select(func.count())
        .select_from(WorkspaceMember)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.role == Role.ADMIN.value,
            WorkspaceMember.membership_status == MembershipStatus.ACTIVE.value,
            User.status == UserStatus.ACTIVE.value,
        )
    )
    return count or 0


def delete(db: Session, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Remove the membership. Its sessions go with it (FK cascade); the user row stays, so
    history keeps their name.
    """
    db.execute(
        sql_delete(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id
        )
    )
