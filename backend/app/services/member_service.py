"""Workspace members: Admins list them, invite one by link, change a role and remove one
(SCRUM-146, SCRUM-150).

A workspace always keeps at least one active Admin. Changes take the workspace row's lock first,
so two Admins can't demote or remove each other at the same time. Audit entries never carry an
email: every role can read the append-only log.

An invite link holds a random 256-bit token after ``#``, so it never reaches a server log or a
``Referer``. Only its SHA-256 is stored, it works once, and accepting it never changes the
password of someone who already belongs to a workspace.
"""

import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, ForbiddenError
from app.core.logging import get_logger
from app.core.passwords import hash_password
from app.core.permissions import Capability, Role
from app.models import User, WorkspaceMember
from app.models.enums import MembershipStatus, UserStatus
from app.repositories import identity
from app.repositories import members as member_repository
from app.schemas.common import Page
from app.schemas.members import MemberInviteOut, MemberOut
from app.services.audit import Actor, AuditTarget, record_audit
from app.services.auth_service import Principal, hash_token
from app.services.authz import ensure_can, found

INVITE_LIFETIME = timedelta(days=7)

logger = get_logger(__name__)


class LastAdminError(ConflictError):
    code = "last_admin"
    message = "The workspace needs at least one active Admin."


class AlreadyMemberError(ConflictError):
    code = "already_member"
    message = "This email can't be invited: it already has an account that is in use."


class InvalidInviteError(ForbiddenError):
    """One answer for a wrong, used and expired link. Never a 401: the frontend would take that
    for an ended session.
    """

    code = "invalid_invite"
    message = "This invite link is not valid. Ask an Admin for a new one."


def _out(membership: WorkspaceMember, user: User) -> MemberOut:
    return MemberOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=Role(membership.role),
        joined_at=membership.joined_at,
    )


def _is_active_admin(membership: WorkspaceMember, user: User) -> bool:
    return (
        membership.role == Role.ADMIN.value
        and membership.membership_status == MembershipStatus.ACTIVE.value
        and user.status == UserStatus.ACTIVE.value
    )


def _lock_as_admin(db: Session, principal: Principal) -> None:
    """Take the workspace lock, then check the caller again.

    The principal was read before the lock: an Admin demoted, removed or disabled while this
    request waited must not change a role (their own included) or leave a new link behind.
    """
    member_repository.lock_workspace(db, principal.workspace_id)
    caller = member_repository.get(db, principal.workspace_id, principal.user_id)
    if caller is None or not _is_active_admin(*caller):
        raise ForbiddenError()


def _keep_an_admin(db: Session, membership: WorkspaceMember, user: User) -> None:
    """Refuse to take the Admin role from the only one who can still act. Call under the lock."""
    if (
        _is_active_admin(membership, user)
        and member_repository.count_active_admins(db, membership.workspace_id) <= 1
    ):
        raise LastAdminError()


def list_members(
    db: Session, principal: Principal, *, page: int, page_size: int
) -> Page[MemberOut]:
    ensure_can(principal, Capability.MANAGE_WORKSPACE)
    rows, total = member_repository.list_page(
        db, principal.workspace_id, offset=(page - 1) * page_size, limit=page_size
    )
    return Page[MemberOut](
        items=[_out(membership, user) for membership, user in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def invite_member(
    db: Session,
    principal: Principal,
    *,
    email: str,
    role: Role,
    site_origin: str,
    now: datetime | None = None,
) -> MemberInviteOut:
    """Create the email's one open invite; an earlier link of it stops working."""
    ensure_can(principal, Capability.MANAGE_WORKSPACE)
    now = now or datetime.now(UTC)
    workspace_id = principal.workspace_id
    _lock_as_admin(db, principal)
    member_repository.purge_expired_invites(db, workspace_id, now=now)

    user = identity.get_user_by_email(db, email)
    if user is not None and (
        user.status != UserStatus.ACTIVE.value or identity.has_membership(db, user.id)
    ):
        # The same answer for a member here, a member elsewhere and a disabled account: it doesn't
        # say which. An Admin can still tell that an email missing from their list has an account.
        raise AlreadyMemberError()

    token = secrets.token_urlsafe(32)
    expires_at = now + INVITE_LIFETIME
    invite_id = member_repository.upsert_invite(
        db,
        workspace_id,
        email=email,
        role=role,
        token_hash=hash_token(token),
        created_by=principal.user_id,
        created_at=now,
        expires_at=expires_at,
    )
    record_audit(
        db,
        principal.actor,
        "member.invited",
        AuditTarget("member_invite", invite_id),
        {"role": role.value},
    )
    db.commit()
    return MemberInviteOut(
        id=invite_id,
        email=email,
        role=role,
        expires_at=expires_at,
        invite_url=f"{site_origin.rstrip('/')}/invite#{token}",
    )


def _refused(reason: str) -> InvalidInviteError:
    logger.info("invite refused", reason=reason)
    return InvalidInviteError()


def accept_invite(
    db: Session, *, token: str, display_name: str, password: str, now: datetime | None = None
) -> str:
    """Use up an invite link and give its email the invited role. Returns the email; no session
    is created.

    The claim comes first, so a request without a valid token costs no password hashing. A
    refusal rolls the claim back. Only a new user, or an active one without any membership (a
    removed member), gets the password: a link can't take over an account in use. A returning
    member keeps their name, because history shows it: a new one would relabel past approvals.
    """
    now = now or datetime.now(UTC)
    try:
        with db.begin_nested():
            invite = identity.claim_member_invite(db, hash_token(token), now)
            if invite is None:
                raise _refused("unknown_or_expired")
            # Locked before the membership check, so two links of one email can't both pass it.
            user = identity.lock_user_by_email(db, invite.email)
            if user is None:
                user = User(
                    email=invite.email,
                    display_name=display_name,
                    password_hash=hash_password(password),
                )
                identity.add(db, user)
            elif user.status != UserStatus.ACTIVE.value or identity.has_membership(db, user.id):
                raise _refused("account_in_use")
            else:
                user.password_hash = hash_password(password)
            identity.add(
                db,
                WorkspaceMember(
                    workspace_id=invite.workspace_id, user_id=user.id, role=invite.role
                ),
            )
            record_audit(
                db,
                Actor.user(invite.workspace_id, user.id),
                "member.joined",
                AuditTarget("user", user.id),
                {"role": invite.role, "invite_id": str(invite.id)},
            )
            email = user.email
    except IntegrityError:
        # Another accept created the same user or membership first.
        raise _refused("conflict") from None
    db.commit()
    return email


def update_role(db: Session, principal: Principal, member_id: uuid.UUID, role: Role) -> MemberOut:
    ensure_can(principal, Capability.MANAGE_WORKSPACE)
    _lock_as_admin(db, principal)
    membership, user = found(member_repository.get(db, principal.workspace_id, member_id))
    previous = Role(membership.role)
    if previous is role:
        return _out(membership, user)
    _keep_an_admin(db, membership, user)

    membership.role = role.value
    db.flush()
    if previous is Role.ADMIN:
        # No way back in through a link they created for themselves.
        member_repository.delete_invites_by(db, principal.workspace_id, user.id)
    record_audit(
        db,
        principal.actor,
        "member.role_changed",
        AuditTarget("user", user.id),
        {"changes": {"role": {"from": previous.value, "to": role.value}}},
    )
    db.commit()
    return _out(membership, user)


def remove_member(db: Session, principal: Principal, member_id: uuid.UUID) -> None:
    ensure_can(principal, Capability.MANAGE_WORKSPACE)
    _lock_as_admin(db, principal)
    membership, user = found(member_repository.get(db, principal.workspace_id, member_id))
    _keep_an_admin(db, membership, user)

    role = membership.role
    # Their sessions and the open invites they created go with the membership (FK cascades).
    member_repository.delete(db, principal.workspace_id, user.id)
    # An invite addressed to them (created while they were accepting an earlier one) would let
    # them straight back in.
    member_repository.delete_invite_for(db, principal.workspace_id, user.email)
    record_audit(
        db,
        principal.actor,
        "member.removed",
        AuditTarget("user", user.id),
        {"role": role},
    )
    db.commit()
