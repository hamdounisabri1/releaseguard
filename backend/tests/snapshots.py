"""Row counts of every table a refused request could write, for "nothing is written" asserts
(SCRUM-53): take ``before = table_counts(db)``, make the refused call, compare.
"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    ApprovalDecision,
    AuditLog,
    Deployment,
    DeploymentEvent,
    Job,
    Release,
    WebhookDelivery,
)

TABLES = (Release, Deployment, DeploymentEvent, ApprovalDecision, AuditLog, Job, WebhookDelivery)


def table_counts(db: Session) -> dict[str, int]:
    """``{table name: row count}`` for releases, deployments, events, audit, jobs, deliveries."""
    db.flush()
    return {
        model.__tablename__: db.scalar(select(func.count()).select_from(model)) or 0
        for model in TABLES
    }
