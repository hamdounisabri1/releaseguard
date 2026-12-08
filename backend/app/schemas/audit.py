"""Response body for ``GET /audit-logs``."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.models.enums import ActorType


class AuditLogOut(BaseModel):
    id: uuid.UUID
    actor_type: ActorType
    actor_id: uuid.UUID | None = Field(description="The user; null for the system and CI.")
    actor_name: str | None = Field(description="The user's display name, when a user acted.")
    action: str = Field(description="`<area>.<verb>`, for example `deployment.approved`.")
    target_type: str
    target_id: uuid.UUID | None
    details: dict[str, Any]
    request_id: str | None
    created_at: datetime
