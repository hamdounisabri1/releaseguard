"""Health check results, always scoped to one workspace.

Rows are never updated. Only retention deletes (scheduled rows, which is also what a trigger
allows besides ``test`` rows; it refuses the rest).
"""

import uuid
from collections.abc import Sequence

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import HealthCheck
from app.models.enums import HealthCheckKind


def add(db: Session, workspace_id: uuid.UUID, row: HealthCheck) -> HealthCheck:
    if row.workspace_id != workspace_id:
        raise ValueError("health check belongs to another workspace")
    db.add(row)
    db.flush()
    return row


def latest_for_environment(
    db: Session, workspace_id: uuid.UUID, environment_id: uuid.UUID, *, kind: str
) -> HealthCheck | None:
    """An environment's newest check of one ``kind``."""
    return db.scalars(
        select(HealthCheck)
        .where(
            HealthCheck.workspace_id == workspace_id,
            HealthCheck.environment_id == environment_id,
            HealthCheck.kind == kind,
        )
        .order_by(HealthCheck.checked_at.desc(), HealthCheck.id)
        .limit(1)
    ).first()


def delete_tests_for_environment(
    db: Session,
    workspace_id: uuid.UUID,
    environment_id: uuid.UUID,
    *,
    keep_id: uuid.UUID | None = None,
) -> int:
    """Delete an environment's ``test`` rows (the trigger allows only those and scheduled ones),
    except ``keep_id``. Returns how many were deleted.
    """
    stmt = delete(HealthCheck).where(
        HealthCheck.workspace_id == workspace_id,
        HealthCheck.environment_id == environment_id,
        HealthCheck.kind == HealthCheckKind.TEST.value,
    )
    if keep_id is not None:
        stmt = stmt.where(HealthCheck.id != keep_id)
    result = db.execute(stmt)
    return int(result.rowcount)  # type: ignore[attr-defined]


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
