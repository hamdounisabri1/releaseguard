"""Request and response bodies for approval decisions and the approvals inbox."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.models.enums import ApprovalDecisionType, EnvironmentType
from app.schemas.deployments import DeploymentOut


class DecisionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: ApprovalDecisionType
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = (
        Field(default=None, description="Required when the environment's policy says so.")
    )


class ApprovalDecisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    deployment_id: uuid.UUID
    reviewer_id: uuid.UUID
    decision: ApprovalDecisionType
    comment: str | None
    decided_at: datetime


class DecisionResult(BaseModel):
    """The recorded decision and the deployment as it is after it (Queued once the approvals
    are reached, Rejected on a rejection, otherwise still Awaiting approval).
    """

    decision: ApprovalDecisionOut
    deployment: DeploymentOut


class PromotionEvidence(BaseModel):
    environment_id: uuid.UUID
    deployment_id: uuid.UUID
    finished_at: datetime | None


class ApprovalStatusFilter(StrEnum):
    PENDING = "pending"


class ApprovalItem(BaseModel):
    """One request waiting for a decision."""

    deployment_id: uuid.UUID
    release_id: uuid.UUID
    release_version: str
    commit_sha: str
    image_digest: str
    application_id: uuid.UUID
    application_name: str
    environment_id: uuid.UUID
    environment_type: EnvironmentType
    requested_by: uuid.UUID | None
    requested_by_name: str | None
    created_at: datetime
    approval_expires_at: datetime
    min_approvals: int
    approvals: int
    reason: str | None
    promotion: PromotionEvidence | None = Field(
        description="The Succeeded deployment in the environment the release promotes from."
    )
