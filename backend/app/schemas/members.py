"""Workspace members (SCRUM-146)."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.core.permissions import Role


class MemberOut(BaseModel):
    id: uuid.UUID = Field(description="The member's user id.")
    email: str
    display_name: str
    role: Role
    joined_at: datetime


class MemberRoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role
