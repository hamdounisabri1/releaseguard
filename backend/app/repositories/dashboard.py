"""Reads only the dashboard needs. Its totals come from the repositories behind each list."""

import uuid
from collections.abc import Sequence
from typing import NamedTuple

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.models import Application, Deployment, Environment, Job, Release
from app.models.enums import ApplicationStatus, JobStatus
from app.repositories.environments import PROMOTION_ORDER


class MatrixRow(NamedTuple):
    """One environment of one application. The environment columns are None for an application
    that has none, the last three for an environment with nothing live.
    """

    application_id: uuid.UUID
    application_name: str
    environment_id: uuid.UUID | None
    environment_type: str | None
    health_status: str | None
    current_deployment_id: uuid.UUID | None
    current_version: str | None
    current_status: str | None


def environment_matrix(db: Session, workspace_id: uuid.UUID) -> list[MatrixRow]:
    """Every active application with its environments, by name then promotion order."""
    rows = db.execute(
        select(
            Application.id,
            Application.name,
            Environment.id,
            Environment.environment_type,
            Environment.health_status,
            Deployment.id,
            Release.version,
            Deployment.status,
        )
        .outerjoin(
            Environment,
            and_(
                Environment.application_id == Application.id,
                Environment.workspace_id == workspace_id,
            ),
        )
        .outerjoin(
            Deployment,
            and_(
                Deployment.id == Environment.current_deployment_id,
                Deployment.workspace_id == workspace_id,
            ),
        )
        .outerjoin(
            Release,
            and_(Release.id == Deployment.release_id, Release.workspace_id == workspace_id),
        )
        .where(
            Application.workspace_id == workspace_id,
            Application.status == ApplicationStatus.ACTIVE.value,
        )
        .order_by(Application.name, Application.id, PROMOTION_ORDER)
    ).all()
    return [MatrixRow(*row) for row in rows]


def dead_jobs(db: Session, workspace_id: uuid.UUID, limit: int) -> tuple[Sequence[Job], int]:
    """The workspace's jobs that gave up, latest first, plus their total. Jobs with no
    workspace (global sweeps) belong to nobody's dashboard.
    """
    condition = and_(Job.workspace_id == workspace_id, Job.status == JobStatus.DEAD.value)
    total = db.scalar(select(func.count()).select_from(Job).where(condition)) or 0
    jobs = db.scalars(
        select(Job).where(condition).order_by(Job.updated_at.desc(), Job.id).limit(limit)
    ).all()
    return jobs, total
