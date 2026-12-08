"""Approval decisions and the approvals inbox, always scoped to one workspace.

Only ``approval_service`` writes here. A decision is append-only (a database trigger refuses
UPDATE and DELETE).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Application,
    ApprovalDecision,
    Deployment,
    Environment,
    Release,
    User,
)
from app.models.enums import ApplicationStatus, ApprovalDecisionType, DeploymentStatus


def add_decision(
    db: Session, workspace_id: uuid.UUID, decision: ApprovalDecision
) -> ApprovalDecision:
    if decision.workspace_id != workspace_id:
        raise ValueError("decision belongs to another workspace")
    db.add(decision)
    db.flush()
    return decision


def has_decided(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID, reviewer_id: uuid.UUID
) -> bool:
    return (
        db.scalar(
            select(ApprovalDecision.id).where(
                ApprovalDecision.workspace_id == workspace_id,
                ApprovalDecision.deployment_id == deployment_id,
                ApprovalDecision.reviewer_id == reviewer_id,
            )
        )
        is not None
    )


def count_approvals(db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(ApprovalDecision)
            .where(
                ApprovalDecision.workspace_id == workspace_id,
                ApprovalDecision.deployment_id == deployment_id,
                ApprovalDecision.decision == ApprovalDecisionType.APPROVE.value,
            )
        )
        or 0
    )


def list_decisions(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID
) -> Sequence[ApprovalDecision]:
    return db.scalars(
        select(ApprovalDecision)
        .where(
            ApprovalDecision.workspace_id == workspace_id,
            ApprovalDecision.deployment_id == deployment_id,
        )
        .order_by(ApprovalDecision.decided_at, ApprovalDecision.id)
    ).all()


def promotion_evidence(
    db: Session, workspace_id: uuid.UUID, release_id: uuid.UUID, environment_id: uuid.UUID
) -> Deployment | None:
    """The release's latest Succeeded deployment in the environment it promotes from."""
    return db.scalar(
        select(Deployment)
        .where(
            Deployment.workspace_id == workspace_id,
            Deployment.release_id == release_id,
            Deployment.environment_id == environment_id,
            Deployment.status == DeploymentStatus.SUCCEEDED.value,
        )
        .order_by(Deployment.finished_at.desc().nulls_last(), Deployment.id)
        .limit(1)
    )


@dataclass(frozen=True, slots=True)
class PendingRow:
    """A request waiting for a decision, with what a reviewer needs to judge it."""

    deployment: Deployment
    release_version: str
    commit_sha: str
    image_digest: str
    application_id: uuid.UUID
    application_name: str
    environment_type: str
    requester_name: str | None
    approvals: int


def list_pending(
    db: Session, workspace_id: uuid.UUID, *, now: datetime, offset: int, limit: int
) -> tuple[list[PendingRow], int]:
    """Awaiting-approval requests that can still be decided (not past their expiry, not stale,
    of applications not archived), oldest first, plus the total."""
    approvals = (
        select(func.count())
        .select_from(ApprovalDecision)
        .where(
            ApprovalDecision.workspace_id == Deployment.workspace_id,
            ApprovalDecision.deployment_id == Deployment.id,
            ApprovalDecision.decision == ApprovalDecisionType.APPROVE.value,
        )
        .correlate(Deployment)
        .scalar_subquery()
    )
    query = (
        select(
            Deployment,
            Release.version,
            Release.commit_sha,
            Release.image_digest,
            Application.id,
            Application.name,
            Environment.environment_type,
            User.display_name,
            approvals,
        )
        .join(
            Release,
            (Release.id == Deployment.release_id) & (Release.workspace_id == workspace_id),
        )
        .join(
            Environment,
            (Environment.id == Deployment.environment_id)
            & (Environment.workspace_id == workspace_id),
        )
        .join(
            Application,
            (Application.id == Release.application_id) & (Application.workspace_id == workspace_id),
        )
        .outerjoin(User, User.id == Deployment.requested_by)
        .where(
            Deployment.workspace_id == workspace_id,
            Deployment.status == DeploymentStatus.AWAITING_APPROVAL.value,
            Deployment.approval_expires_at > now,
            Application.status != ApplicationStatus.ARCHIVED.value,
            # A stale request (the environment changed since) can never be decided.
            Environment.current_deployment_id.is_not_distinct_from(Deployment.base_deployment_id),
        )
    )
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(
        query.order_by(Deployment.created_at, Deployment.id).offset(offset).limit(limit)
    ).all()
    return [_pending(row) for row in rows], total


def _pending(row: Sequence[Any]) -> PendingRow:
    return PendingRow(
        deployment=row[0],
        release_version=row[1],
        commit_sha=row[2],
        image_digest=row[3],
        application_id=row[4],
        application_name=row[5],
        environment_type=row[6],
        requester_name=row[7],
        approvals=row[8],
    )
