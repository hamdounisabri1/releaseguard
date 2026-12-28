"""Workspace members: Admins list them, change a role and remove one (SCRUM-146).

A workspace always keeps at least one active Admin. Changes take the workspace row's lock first,
so two Admins can't demote or remove each other at the same time. Audit entries never carry an
email: every role can read the append-only log.
"""

import uuid

from sqlalchemy.orm import Session

from app.core.errors import ConflictError
from app.core.permissions import Capability, Role
from app.models import User, WorkspaceMember
from app.models.enums import MembershipStatus, UserStatus
from app.repositories import members as member_repository
from app.schemas.common import Page
from app.schemas.members import MemberOut
from app.services.audit import AuditTarget, record_audit
from app.services.auth_service import Principal
from app.services.authz import ensure_can, found


class LastAdminError(ConflictError):
    code = "last_admin"
    message = "The workspace needs at least one active Admin."


def _out(membership: WorkspaceMember, user: User) -> MemberOut:
    return MemberOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=Role(membership.role),
        joined_at=membership.joined_at,
    )


def _keep_an_admin(db: Session, membership: WorkspaceMember, user: User) -> None:
    """Refuse to take the Admin role from the only one who can still act. Call under the lock."""
    active_admin = (
        membership.role == Role.ADMIN.value
        and membership.membership_status == MembershipStatus.ACTIVE.value
        and user.status == UserStatus.ACTIVE.value
    )
    if active_admin and member_repository.count_active_admins(db, membership.workspace_id) <= 1:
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


def update_role(db: Session, principal: Principal, member_id: uuid.UUID, role: Role) -> MemberOut:
    ensure_can(principal, Capability.MANAGE_WORKSPACE)
    member_repository.lock_workspace(db, principal.workspace_id)
    membership, user = found(member_repository.get(db, principal.workspace_id, member_id))
    previous = Role(membership.role)
    if previous is role:
        return _out(membership, user)
    _keep_an_admin(db, membership, user)

    membership.role = role.value
    db.flush()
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
    member_repository.lock_workspace(db, principal.workspace_id)
    membership, user = found(member_repository.get(db, principal.workspace_id, member_id))
    _keep_an_admin(db, membership, user)

    role = membership.role
    member_repository.delete(db, principal.workspace_id, user.id)
    record_audit(
        db,
        principal.actor,
        "member.removed",
        AuditTarget("user", user.id),
        {"role": role},
    )
    db.commit()
