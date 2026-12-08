"""Workspace request and response bodies, and the workspace settings (guide §9)."""

import uuid
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.environments import _reject_nulls


class WorkspaceSettings(BaseModel):
    """Stored as JSONB in ``workspaces.settings``. Unknown keys in the stored row are ignored."""

    model_config = ConfigDict(extra="ignore")

    block_self_approval: bool = Field(
        default=False,
        description="Refuse an approval from the person who requested the deployment.",
    )


class WorkspaceSettingsUpdate(BaseModel):
    """Only the fields sent change. Unknown fields and nulls are a 422."""

    model_config = ConfigDict(extra="forbid")

    block_self_approval: bool | None = None

    @model_validator(mode="after")
    def _no_nulls(self) -> Self:
        _reject_nulls(self)
        return self


class WorkspaceDetailOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    settings: WorkspaceSettings
