"""Request and response bodies for ``/deployments``."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import (
    DeploymentErrorCode,
    DeploymentStatus,
    EnvironmentType,
    EventSource,
    OperationType,
)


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


class DeploymentItem(DeploymentOut):
    """A deployment with what a list or details page shows next to its status: the
    application, the environment and the release version (frontend.md).
    """

    application_id: uuid.UUID
    application_name: str
    environment_type: EnvironmentType
    release_version: str


class DeploymentEventOut(BaseModel):
    """One status change on the deployment's timeline."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    from_status: DeploymentStatus | None = Field(description="Null for the creation event.")
    to_status: DeploymentStatus
    source: EventSource
    actor_id: uuid.UUID | None = Field(description="Null when the system moved it.")
    actor_name: str | None = Field(description="The actor's display name, when a person.")
    details: dict[str, Any]
    created_at: datetime
