"""Workspace members and their invite links (SCRUM-146, SCRUM-150)."""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.core.permissions import Role
from app.schemas.auth import EMAIL_MAX_LENGTH, DisplayName, _must_contain_at, _normalize_email

InviteEmail = Annotated[
    str,
    Field(max_length=4 * EMAIL_MAX_LENGTH),
    AfterValidator(_normalize_email),
    AfterValidator(_must_contain_at),
]


class MemberInviteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: InviteEmail
    role: Role


class MemberInviteOut(BaseModel):
    id: uuid.UUID = Field(description="The invite's id.")
    email: str
    role: Role
    expires_at: datetime
    invite_url: str = Field(
        description="The link to give to the invited person. This response is the only place it "
        "appears: it works once and until `expires_at`."
    )


class InviteAccept(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=200)
    display_name: DisplayName = Field(
        description="Used for a new account. A removed member who comes back keeps their name."
    )
    password: str = Field(min_length=12, max_length=1024)


class InviteAccepted(BaseModel):
    email: str = Field(description="Sign in with it and the chosen password.")


class MemberOut(BaseModel):
    id: uuid.UUID = Field(description="The member's user id.")
    email: str
    display_name: str
    role: Role
    joined_at: datetime


class MemberRoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role
