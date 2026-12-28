"""``/workspace/members``: Admins list members, invite one, change a role and remove one
(SCRUM-146, SCRUM-150), plus the public ``POST /invites/accept``.

The router has no prefix, because of that public route. That is also why the 401 is declared per
route.
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.deps import DbSession, require_capability
from app.core.permissions import Capability
from app.schemas.common import Page
from app.schemas.errors import UNAUTHORIZED_RESPONSE, ErrorResponse
from app.schemas.members import (
    InviteAccept,
    InviteAccepted,
    MemberInviteCreate,
    MemberInviteOut,
    MemberOut,
    MemberRoleUpdate,
)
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


@router.post(
    "/workspace/members",
    status_code=status.HTTP_201_CREATED,
    summary="Invite a member by link (Admin)",
    responses={
        **_ADMIN_ONLY,
        409: {
            "model": ErrorResponse,
            "description": "The email already has an account in use (`already_member`).",
        },
    },
    description="Returns `invite_url`, shown only here: it works once, for 7 days. Inviting the "
    "same email again replaces the earlier link. Removing or demoting the Admin who sent it "
    "cancels it. Writes the audit entry `member.invited`, without the email or the link.",
)
def invite_member(
    body: MemberInviteCreate, principal: Manager, db: DbSession, request: Request
) -> MemberInviteOut:
    return member_service.invite_member(
        db,
        principal,
        email=body.email,
        role=body.role,
        site_origin=request.app.state.settings.site_origin,
    )


@router.post(
    "/invites/accept",
    summary="Accept an invite link (public)",
    responses={
        403: {
            "model": ErrorResponse,
            "description": "The link is wrong, used or expired (`invalid_invite`).",
        },
    },
    description="Creates the invited person's account with this name and password and gives them "
    "the invited role. A removed member who comes back gets the new password and keeps their name. "
    "No session is created: sign in with `POST /auth/login`. Writes the audit entry "
    "`member.joined`.",
)
def accept_invite(body: InviteAccept, db: DbSession) -> InviteAccepted:
    email = member_service.accept_invite(
        db, token=body.token, display_name=body.display_name, password=body.password
    )
    return InviteAccepted(email=email)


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
