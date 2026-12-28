"""``/workspace/members``: Admins list members, change a role and remove one (SCRUM-146).

The router has no prefix, so a public member route outside ``/workspace`` can live here too.
That is also why the 401 is declared per route.
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.schemas.common import Page
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.schemas.members import MemberOut, MemberRoleUpdate
from app.services import member_service
from app.services.auth_service import Principal

router = APIRouter(tags=["members"])

Manager = Annotated[Principal, Depends(require_capability(Capability.MANAGE_WORKSPACE))]

_ADMIN_ONLY: dict[int | str, dict[str, Any]] = {
    **UNAUTHORIZED_RESPONSE,
    403: {"model": ErrorResponse, "description": "Only an Admin manages members (`forbidden`)."},
}
_ONE_MEMBER: dict[int | str, dict[str, Any]] = {
    **_ADMIN_ONLY,
    404: {"model": ErrorResponse, "description": "No such member in your workspace."},
    409: {
        "model": ErrorResponse,
        "description": "The workspace would be left without an active Admin (`last_admin`).",
    },
}


@router.get(
    "/workspace/members",
    summary="The workspace's members, oldest first (Admin)",
    responses=_ADMIN_ONLY,
)
def list_members(
    principal: Manager,
    db: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> Page[MemberOut]:
    return member_service.list_members(db, principal, page=page, page_size=page_size)


@router.patch(
    "/workspace/members/{member_id}",
    summary="Change a member's role (Admin)",
    responses=_ONE_MEMBER,
    description="`member_id` is the member's user id. The new role applies to their next "
    "request. Sending the current role changes nothing. A change writes the audit entry "
    "`member.role_changed`.",
)
def update_member_role(
    member_id: uuid.UUID, body: MemberRoleUpdate, principal: Manager, db: DbSession
) -> MemberOut:
    return member_service.update_role(db, principal, member_id, body.role)


@router.delete(
    "/workspace/members/{member_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a member (Admin)",
    responses=_ONE_MEMBER,
    description="Ends the member's sessions. The user row stays, so deployments and the audit "
    "log keep their name. Writes the audit entry `member.removed`.",
)
def remove_member(member_id: uuid.UUID, principal: Manager, db: DbSession) -> None:
    member_service.remove_member(db, principal, member_id)
