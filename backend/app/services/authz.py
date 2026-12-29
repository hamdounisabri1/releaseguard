"""Authorization helpers for services: the second check behind the route dependencies, and the
404-for-another-workspace rule.
"""

from sqlalchemy.orm import Session

from app.core.errors import ForbiddenError, NotFoundError
from app.core.permissions import Capability, Role, has_capability
from app.repositories import members as member_repository
from app.services.auth_service import Principal


def ensure_can(principal: Principal, capability: Capability) -> None:
    """403 when the caller's role lacks ``capability`` in their own workspace."""
    if not principal.can(capability):
        raise ForbiddenError()


def ensure_still_can(db: Session, principal: Principal, capability: Capability) -> Role:
    """``ensure_can`` against the membership as it is now, holding it until the transaction ends.

    The principal's role was read when the request started. 403 when the caller has since been
    removed or disabled, or their current role lacks ``capability``. Returns the current role,
    for a rule that depends on it: never use ``principal.role`` after this.

    Lock order: a membership change locks the workspace row, then the membership, then what a
    removal cascades to (sessions, then the rows naming them). Take the workspace row lock, if
    the caller needs it, before this; take a session or anything it cascades to only after.
    """
    membership = member_repository.lock_active(db, principal.workspace_id, principal.user_id)
    if membership is None or not has_capability(Role(membership.role), capability):
        raise ForbiddenError()
    return Role(membership.role)


def found[T](resource: T | None) -> T:
    """404 when a workspace-scoped lookup found nothing.

    Repositories filter by the caller's workspace, so a resource in another workspace comes back
    as ``None`` and gets the same 404 as one that doesn't exist (its existence is never confirmed).
    """
    if resource is None:
        raise NotFoundError()
    return resource
