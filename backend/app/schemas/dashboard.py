"""The dashboard summary (GET /dashboard/summary, guide §9)."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import DeploymentStatus, EnvironmentType, HealthStatus
from app.schemas.approvals import ApprovalItem
from app.schemas.deployments import DeploymentItem


class DashboardCounts(BaseModel):
    """Each number is the `total` of the list it links to."""

    applications: int = Field(description="Active applications, now.")
    succeeded: int = Field(description="Deployments created in the range that succeeded.")
    failed: int = Field(description="Deployments created in the range that failed.")
    unhealthy: int = Field(description="Deployments created in the range that are unhealthy.")
    pending_approvals: int = Field(description="Requests that can still be decided, now.")
    unhealthy_environments: int = Field(description="Environments of active applications, now.")
    dead_jobs: int = Field(description="Background jobs that gave up, now.")


class MatrixEnvironment(BaseModel):
    id: uuid.UUID
    environment_type: EnvironmentType
    health_status: HealthStatus
    current_deployment_id: uuid.UUID | None
    current_version: str | None
    current_status: DeploymentStatus | None


class MatrixApplication(BaseModel):
    application_id: uuid.UUID
    application_name: str
    environments: list[MatrixEnvironment] = Field(description="In promotion order.")


class DeadJobOut(BaseModel):
    """A background job that gave up. Its payload is never returned."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    last_error: str | None = Field(description="The error's class name, never its message.")
    attempts: int
    updated_at: datetime


class DashboardSummaryOut(BaseModel):
    range_from: datetime
    range_to: datetime
    counts: DashboardCounts
    success_rate: float | None = Field(
        description="succeeded / (succeeded + failed + unhealthy) in the range; null when none."
    )
    matrix: list[MatrixApplication]
    recent: list[DeploymentItem] = Field(description="The newest 10 deployments, any date.")
    failures: list[DeploymentItem] = Field(
        description="The newest 5 failed or unhealthy deployments in the range."
    )
    pending: list[ApprovalItem] = Field(description="The 5 oldest requests waiting.")
    dead_jobs: list[DeadJobOut] = Field(description="The 10 latest to give up.")
