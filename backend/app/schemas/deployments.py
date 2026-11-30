"""Request and response bodies for ``/deployments``."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import DeploymentErrorCode, DeploymentStatus, OperationType


class DeploymentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    release_id: uuid.UUID
    environment_id: uuid.UUID = Field(description="An environment of the release's application.")
    reason: str | None = Field(default=None, max_length=500)


class DeploymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    release_id: uuid.UUID
    environment_id: uuid.UUID
    operation_type: OperationType
    status: DeploymentStatus
    requested_by: uuid.UUID | None = Field(description="Null when the policy started it.")
    reason: str | None
    workflow_run_id: int | None
    workflow_url: str | None
    error_code: DeploymentErrorCode | None
    error_summary: str | None
    created_at: datetime
    dispatched_at: datetime | None
    finished_at: datetime | None
