"""Workspace memberships with their users and open invites, always scoped to one workspace
(SCRUM-146, SCRUM-150).
"""

import uuid
from datetime import datetime

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import MemberInvite, User, Workspace, WorkspaceMember
from app.models.enums import MembershipStatus, UserStatus


def upsert_invite(
    db: Session,
    workspace_id: uuid.UUID,
    *,
    email: str,
    role: Role,
    token_hash: bytes,
    created_by: uuid.UUID,
    created_at: datetime,
    expires_at: datetime,
) -> uuid.UUID:
    """Store the one open invite of an email; a new one replaces every field, so the earlier
    link stops working and the invite now belongs to whoever sent it last.
    """
    values = {
        "id": uuid.uuid4(),
        "role": role.value,
        "token_hash": token_hash,
        "created_by": created_by,
        "created_at": created_at,
        "expires_at": expires_at,
    }
    statement = insert(MemberInvite).values(workspace_id=workspace_id, email=email, **values)
    return db.execute(
        statement.on_conflict_do_update(
            index_elements=[MemberInvite.workspace_id, MemberInvite.email], set_=values
        ).returning(MemberInvite.id)
    ).scalar_one()


def purge_expired_invites(db: Session, workspace_id: uuid.UUID, *, now: datetime) -> None:
    db.execute(
        sql_delete(MemberInvite).where(
            MemberInvite.workspace_id == workspace_id, MemberInvite.expires_at <= now
        )
    )


def delete_invites_by(db: Session, workspace_id: uuid.UUID, created_by: uuid.UUID) -> None:
    """Revoke the open invites one member sent."""
    db.execute(
        sql_delete(MemberInvite).where(
            MemberInvite.workspace_id == workspace_id, MemberInvite.created_by == created_by
        )
    )


def delete_invite_for(db: Session, workspace_id: uuid.UUID, email: str) -> None:
    """Revoke the open invite addressed to one email."""
    db.execute(
        sql_delete(MemberInvite).where(
            MemberInvite.workspace_id == workspace_id, MemberInvite.email == email
        )
    )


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


def lock_active(db: Session, workspace_id: uuid.UUID, user_id: uuid.UUID) -> WorkspaceMember | None:
    """The membership as it is now, only while both it and its user are active, held
    ``FOR SHARE`` until the transaction ends: a removal or role change waits for it.

    Not ``FOR KEY SHARE``, which a role change doesn't conflict with.
    """
    return db.scalar(
        select(WorkspaceMember)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
            WorkspaceMember.membership_status == MembershipStatus.ACTIVE.value,
            User.status == UserStatus.ACTIVE.value,
        )
        .with_for_update(read=True, of=WorkspaceMember)
        # The request's own lookup left the old role in the session.
        .execution_options(populate_existing=True)
    )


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
