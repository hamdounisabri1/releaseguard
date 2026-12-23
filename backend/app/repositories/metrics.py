"""Installation-wide counts for ``GET /metrics`` (SCRUM-98).

Deliberately unscoped (see ``UNSCOPED_REPOSITORIES``): the endpoint describes the whole
installation, is reachable only on the private network, and every function returns counts or
a timestamp, never a row, a name or a workspace id.
"""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.applications import Application, Environment
from app.models.deployments import Deployment
from app.models.enums import ApplicationStatus, JobStatus
from app.models.jobs import Job


def deployment_counts(db: Session) -> dict[str, int]:
    rows = db.execute(select(Deployment.status, func.count()).group_by(Deployment.status))
    return {str(status): count for status, count in rows}


def environment_health_counts(db: Session) -> dict[str, int]:
    """Active applications only: an archived one is no longer checked, so its status is frozen."""
    rows = db.execute(
        select(Environment.health_status, func.count())
        .join(Application, Application.id == Environment.application_id)
        .where(Application.status == ApplicationStatus.ACTIVE)
        .group_by(Environment.health_status)
    )
    return {str(health): count for health, count in rows}


def job_counts(db: Session) -> list[tuple[str, str, int]]:
    """``(kind, status, count)`` for every combination that has jobs."""
    rows = db.execute(select(Job.kind, Job.status, func.count()).group_by(Job.kind, Job.status))
    return [(str(kind), str(status), count) for kind, status, count in rows]


def oldest_due_job_run_after(db: Session, now: datetime) -> datetime | None:
    """When the longest-waiting pending job that could already run became due."""
    return db.scalar(
        select(func.min(Job.run_after)).where(Job.status == JobStatus.PENDING, Job.run_after <= now)
    )
