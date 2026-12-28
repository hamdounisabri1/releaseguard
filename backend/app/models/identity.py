"""Users, workspaces, memberships and server-side sessions."""

import uuid
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.permissions import Role
from app.db.base import Base, check_in
from app.models._columns import CreatedAt, Timestamp, UuidPk
from app.models.enums import MembershipStatus, UserStatus


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        # Emails are stored lowercased (no citext extension needed), so the unique key is
        # effectively case-insensitive.
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        check_in("status", UserStatus),
    )

    id: Mapped[UuidPk]
    email: Mapped[str] = mapped_column(String(254), unique=True)
    display_name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20), server_default=UserStatus.ACTIVE.value)
    created_at: Mapped[CreatedAt]


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[UuidPk]
    name: Mapped[str] = mapped_column(String(100))
    slug: Mapped[str] = mapped_column(String(63), unique=True)
    # Workspace policy, e.g. {"block_self_approval": true}.
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[CreatedAt]


class WorkspaceMember(Base):
    __tablename__ = "workspace_members"
    __table_args__ = (
        check_in("role", Role),
        check_in("membership_status", MembershipStatus),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(20))
    membership_status: Mapped[str] = mapped_column(
        String(20), server_default=MembershipStatus.ACTIVE.value
    )
    joined_at: Mapped[CreatedAt]


class UserSession(Base):
    """A login. The cookie holds a random token; only its SHA-256 is stored (ADR-0007)."""

    __tablename__ = "sessions"
    __table_args__ = (
        # A session always belongs to a membership: removing the member ends their sessions.
        ForeignKeyConstraint(
            ["workspace_id", "user_id"],
            ["workspace_members.workspace_id", "workspace_members.user_id"],
            ondelete="CASCADE",
        ),
        Index("ix_sessions_user_id", "user_id"),
    )

    id: Mapped[UuidPk]
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    user_id: Mapped[uuid.UUID]
    workspace_id: Mapped[uuid.UUID]
    created_at: Mapped[CreatedAt]
    last_seen_at: Mapped[Timestamp]  # the idle timeout counts from here
    expires_at: Mapped[Timestamp]  # absolute expiry
    # The GitHub App install `state` this session started (SCRUM-113): its SHA-256 and expiry.
    # One outstanding per session; claiming it clears both, so it works once.
    github_install_state_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    github_install_state_expires_at: Mapped[Timestamp | None]


class MemberInvite(Base):
    """An open invite link (SCRUM-150): only the token's SHA-256 is stored.

    Accepting it deletes the row, so a link works once. One per (workspace, email). It goes with
    its creator's membership, and ``member_service`` deletes it when the creator loses Admin.
    """

    __tablename__ = "member_invites"
    __table_args__ = (
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        check_in("role", Role),
        CheckConstraint("octet_length(token_hash) = 32", name="token_hash_length"),
        UniqueConstraint("workspace_id", "email"),
        ForeignKeyConstraint(
            ["workspace_id", "created_by"],
            ["workspace_members.workspace_id", "workspace_members.user_id"],
            ondelete="CASCADE",
        ),
    )

    id: Mapped[UuidPk]
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id"))
    email: Mapped[str] = mapped_column(String(254))
    role: Mapped[str] = mapped_column(String(20))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    created_by: Mapped[uuid.UUID]
    created_at: Mapped[CreatedAt]
    expires_at: Mapped[Timestamp]


class LoginAttempt(Base):
    """One login attempt, kept 24 h for throttling (SCRUM-110). Never holds a password.

    ``email`` is the normalized (trimmed, lowercased) address as submitted, whether or not an
    account has it, so unknown emails are throttled exactly like known ones. ``client_ip`` is
    the throttling key: an IPv4 address, or the /64 network of an IPv6 one.
    """

    __tablename__ = "login_attempts"
    __table_args__ = (
        Index("ix_login_attempts_email_client_ip_created_at", "email", "client_ip", "created_at"),
        Index("ix_login_attempts_client_ip_created_at", "client_ip", "created_at"),
        Index("ix_login_attempts_created_at", "created_at"),
    )

    id: Mapped[UuidPk]
    email: Mapped[str] = mapped_column(String(254))
    client_ip: Mapped[str] = mapped_column(String(64))
    succeeded: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[CreatedAt]


class SetupToken(Base):
    """The first-run setup token (SCRUM-129, ADR-0009): one row, only its SHA-256 is stored.

    Not a tenant table: it exists before any workspace does. It is replaced on every API start
    while no workspace exists, and ``POST /setup`` uses it up (``used_at``) atomically.
    """

    __tablename__ = "setup_tokens"
    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint("octet_length(token_hash) = 32", name="token_hash_length"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False, default=1)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[CreatedAt]
    used_at: Mapped[Timestamp | None]
