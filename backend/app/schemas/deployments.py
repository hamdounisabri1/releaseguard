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


class RollbackCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    environment_id: uuid.UUID
    release_id: uuid.UUID = Field(
        description="The earlier release to put back: it must have a succeeded deployment in "
        "this environment and not be the current one."
    )
    reason: str = Field(min_length=1, max_length=500)


class RollbackCurrentOut(BaseModel):
    """The environment's current deployment, which a rollback would replace."""

    deployment_id: uuid.UUID
    release_id: uuid.UUID
    version: str
    image_digest: str
    status: DeploymentStatus


class RollbackCandidateOut(BaseModel):
    release_id: uuid.UUID
    version: str
    image_digest: str
    commit_sha: str
    last_succeeded_at: datetime = Field(
        description="When the release last succeeded in this environment."
    )
    deployment_id: uuid.UUID = Field(description="That succeeded deployment.")


class RollbackCandidatesOut(BaseModel):
    environment_id: uuid.UUID
    current: RollbackCurrentOut | None = Field(
        description="Null when the environment has no current deployment (nothing to roll back)."
    )
    items: list[RollbackCandidateOut] = Field(
        description="Releases that succeeded in this environment, except the current one, newest "
        "success first, at most 50."
    )


class DeploymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    release_id: uuid.UUID
    environment_id: uuid.UUID
    operation_type: OperationType
    status: DeploymentStatus
    requested_by: uuid.UUID | None = Field(description="Null when the policy started it.")
    reason: str | None
    rollback_of_deployment_id: uuid.UUID | None = Field(
        description="For a rollback, the deployment it replaces (the environment's current one "
        "when it was requested); null for a deploy."
    )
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
    requested_by_name: str | None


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
