"""Users, memberships and sessions, for authentication.

Not workspace-scoped on purpose: these lookups run *before* the caller's workspace is known
(login, resolving a session cookie, accepting an invite link). Exempt from the scoping rule in
``tests/test_scoping.py``.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Row, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import (
    LoginAttempt,
    MemberInvite,
    SetupToken,
    User,
    UserSession,
    Workspace,
    WorkspaceMember,
)
from app.models.enums import MembershipStatus, UserStatus


def claim_member_invite(
    db: Session, token_hash: bytes, now: datetime
) -> Row[uuid.UUID, uuid.UUID, str, str] | None:
    """Atomically uses up an invite (SCRUM-150): its ``(id, workspace_id, email, role)`` only for
    a current, unexpired token whose creator is still an active Admin. The row is deleted, so a
    second claim finds nothing.
    """
    creator_is_active_admin = (
        select(WorkspaceMember.user_id)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(
            WorkspaceMember.workspace_id == MemberInvite.workspace_id,
            WorkspaceMember.user_id == MemberInvite.created_by,
            WorkspaceMember.role == Role.ADMIN.value,
            WorkspaceMember.membership_status == MembershipStatus.ACTIVE.value,
            User.status == UserStatus.ACTIVE.value,
        )
        .correlate(MemberInvite)
        .exists()
    )
    return db.execute(
        delete(MemberInvite)
        .where(
            MemberInvite.token_hash == token_hash,
            MemberInvite.expires_at > now,
            creator_is_active_admin,
        )
        .returning(
            MemberInvite.id, MemberInvite.workspace_id, MemberInvite.email, MemberInvite.role
        )
    ).one_or_none()


def lock_user_by_email(db: Session, email: str) -> User | None:
    """The user, row-locked until the transaction ends and re-read from the database."""
    return db.scalar(
        select(User)
        .where(User.email == email)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def has_membership(db: Session, user_id: uuid.UUID) -> bool:
    """Whether the user belongs to any workspace, whatever the membership's status."""
    statement = select(WorkspaceMember.user_id).where(WorkspaceMember.user_id == user_id)
    return db.scalar(statement.limit(1)) is not None


def get_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email))


def get_user(db: Session, user_id: uuid.UUID) -> User | None:
    return db.get(User, user_id)


def reload_user(db: Session, user_id: uuid.UUID) -> User | None:
    """The user as the database has it now, unlike ``get_user``, which may return the copy
    this session already holds. It refreshes that copy in place, and takes no lock."""
    return db.scalar(
        select(User).where(User.id == user_id).execution_options(populate_existing=True)
    )


def get_workspace(db: Session, workspace_id: uuid.UUID) -> Workspace | None:
    return db.get(Workspace, workspace_id)


def any_workspace_exists(db: Session) -> bool:
    return db.scalar(select(Workspace.id).limit(1)) is not None


def store_setup_token_hash(
    db: Session, token_hash: bytes, now: datetime, *, keep_unused_after: datetime
) -> bool:
    """Replaces the one setup token (SCRUM-129): a new start invalidates the previous token.

    An unused token created after ``keep_unused_after`` is kept (another API process just
    issued it); returns whether ``token_hash`` was stored.
    """
    statement = insert(SetupToken).values(id=1, token_hash=token_hash, created_at=now)
    stored = db.scalar(
        statement.on_conflict_do_update(
            index_elements=[SetupToken.id],
            set_={"token_hash": token_hash, "created_at": now, "used_at": None},
            where=or_(
                SetupToken.used_at.is_not(None),
                SetupToken.created_at <= keep_unused_after,
            ),
        ).returning(SetupToken.id)
    )
    return stored is not None


def claim_setup_token(db: Session, token_hash: bytes, now: datetime) -> bool:
    """Atomically uses up the setup token: ``True`` only for the current, unused one."""
    claimed = db.scalar(
        update(SetupToken)
        .where(
            SetupToken.id == 1,
            SetupToken.token_hash == token_hash,
            SetupToken.used_at.is_(None),
        )
        .values(used_at=now)
        .returning(SetupToken.id)
    )
    return claimed is not None


def get_workspace_by_slug(db: Session, slug: str) -> Workspace | None:
    return db.scalar(select(Workspace).where(Workspace.slug == slug))


def add(db: Session, row: User | Workspace | WorkspaceMember) -> None:
    """Insert a user, workspace or membership (seed, first-run setup, invite acceptance)."""
    db.add(row)
    db.flush()


def get_membership(
    db: Session, workspace_id: uuid.UUID, user_id: uuid.UUID
) -> WorkspaceMember | None:
    return db.get(WorkspaceMember, (workspace_id, user_id))


def lock_first_active_membership(db: Session, user_id: uuid.UUID) -> WorkspaceMember | None:
    """The workspace a login lands in. v1 has one workspace per user; the oldest one wins.

    The row is locked ``FOR KEY SHARE`` until the login commits, so a concurrent removal
    waits and then cascades the new session away, instead of failing its insert. Login takes
    this lock before it deletes the old session: a removal locks the membership first and
    its sessions second, and the opposite order would deadlock. A role change doesn't wait.
    """
    statement = (
        select(WorkspaceMember)
        .where(
            WorkspaceMember.user_id == user_id,
            WorkspaceMember.membership_status == MembershipStatus.ACTIVE.value,
        )
        .order_by(WorkspaceMember.joined_at, WorkspaceMember.workspace_id)
        .limit(1)
        .with_for_update(read=True, key_share=True)
    )
    return db.scalar(statement)


def get_active_membership(
    db: Session, workspace_id: uuid.UUID, user_id: uuid.UUID
) -> WorkspaceMember | None:
    """The membership, only while both it and its user are active."""
    statement = (
        select(WorkspaceMember)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
            WorkspaceMember.membership_status == MembershipStatus.ACTIVE.value,
            User.status == UserStatus.ACTIVE.value,
        )
    )
    return db.scalar(statement)


def add_session(db: Session, session: UserSession) -> UserSession:
    db.add(session)
    db.flush()
    return session


def get_session_by_token_hash(db: Session, token_hash: bytes) -> UserSession | None:
    return db.scalar(select(UserSession).where(UserSession.token_hash == token_hash))


def touch_session(db: Session, session_id: uuid.UUID, now: datetime) -> bool:
    """Set ``last_seen_at``; ``False`` if the session was deleted since it was read."""
    touched = db.scalar(
        update(UserSession)
        .where(UserSession.id == session_id)
        .values(last_seen_at=now)
        .returning(UserSession.id)
    )
    return touched is not None


def lock_session(db: Session, session_id: uuid.UUID) -> bool:
    """Hold a session until the transaction ends; ``False`` when it is already gone.

    A delete (member removal, logout, login rotation) waits for ``FOR KEY SHARE``. Take it
    before locking or inserting a row that references the session, which the delete updates.
    """
    statement = (
        select(UserSession.id)
        .where(UserSession.id == session_id)
        .with_for_update(read=True, key_share=True)
    )
    return db.scalar(statement) is not None


def delete_session(db: Session, session_id: uuid.UUID) -> None:
    db.execute(delete(UserSession).where(UserSession.id == session_id))


def set_github_install_state(
    db: Session, session_id: uuid.UUID, state_hash: bytes, expires_at: datetime
) -> None:
    """Replaces the session's outstanding install state (one per session)."""
    db.execute(
        update(UserSession)
        .where(UserSession.id == session_id)
        .values(github_install_state_hash=state_hash, github_install_state_expires_at=expires_at)
    )


def claim_github_install_state(
    db: Session, session_id: uuid.UUID, state_hash: bytes, now: datetime
) -> bool:
    """Atomically uses up the session's install state: ``True`` only for this session's own,
    unexpired, unused state. A replay, another session's state or an expired one matches nothing.
    """
    claimed = db.scalar(
        update(UserSession)
        .where(
            UserSession.id == session_id,
            UserSession.github_install_state_hash == state_hash,
            UserSession.github_install_state_expires_at > now,
        )
        .values(github_install_state_hash=None, github_install_state_expires_at=None)
        .returning(UserSession.id)
    )
    return claimed is not None


# --- Login attempts (throttling, SCRUM-110) ------------------------------------------------


def add_login_attempt(
    db: Session, *, email: str, client_ip: str, succeeded: bool, at: datetime
) -> None:
    db.add(LoginAttempt(email=email, client_ip=client_ip, succeeded=succeeded, created_at=at))
    db.flush()


def count_login_failures(
    db: Session, *, client_ip: str, since: datetime, email: str | None = None
) -> int:
    """Failures from ``client_ip`` since ``since``; for one email only when ``email`` is given."""
    statement = select(func.count()).where(*_failure_filter(client_ip, since, email))
    return db.scalar(statement) or 0


def nth_oldest_login_failure(
    db: Session, *, client_ip: str, since: datetime, n: int, email: str | None = None
) -> datetime | None:
    """The time of the ``n``-th oldest failure (0-based) in the same set as the count above."""
    statement = (
        select(LoginAttempt.created_at)
        .where(*_failure_filter(client_ip, since, email))
        .order_by(LoginAttempt.created_at)
        .offset(n)
        .limit(1)
    )
    return db.scalar(statement)


def _failure_filter(client_ip: str, since: datetime, email: str | None) -> list[Any]:
    conditions: list[Any] = [
        LoginAttempt.client_ip == client_ip,
        LoginAttempt.succeeded.is_(False),
        LoginAttempt.created_at >= since,
    ]
    if email is not None:
        conditions.append(LoginAttempt.email == email)
    return conditions


def last_login_success(
    db: Session, *, email: str, client_ip: str, since: datetime
) -> datetime | None:
    """The latest successful login for (email, client IP) since ``since``, if any."""
    statement = select(func.max(LoginAttempt.created_at)).where(
        LoginAttempt.email == email,
        LoginAttempt.client_ip == client_ip,
        LoginAttempt.succeeded.is_(True),
        LoginAttempt.created_at >= since,
    )
    return db.scalar(statement)


def purge_login_attempts(db: Session, *, before: datetime) -> None:
    db.execute(delete(LoginAttempt).where(LoginAttempt.created_at < before))
