"""Health check results, always scoped to one workspace.

Rows are never updated. Only retention deletes (scheduled rows; a trigger refuses the rest).
"""

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import HealthCheck


def add(db: Session, workspace_id: uuid.UUID, row: HealthCheck) -> HealthCheck:
    if row.workspace_id != workspace_id:
        raise ValueError("health check belongs to another workspace")
    db.add(row)
    db.flush()
    return row


def list_for_deployment(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID, *, kind: str
) -> Sequence[HealthCheck]:
    """A deployment's checks of one ``kind``, newest first."""
    return db.scalars(
        select(HealthCheck)
        .where(
            HealthCheck.workspace_id == workspace_id,
            HealthCheck.deployment_id == deployment_id,
            HealthCheck.kind == kind,
        )
        .order_by(HealthCheck.checked_at.desc(), HealthCheck.id)
    ).all()
