"""Environments, always scoped to one workspace."""

import uuid
from collections.abc import Iterable, Sequence

from sqlalchemy import case, select
from sqlalchemy.orm import Session

from app.models import Environment
from app.models.enums import EnvironmentType

# Development, then staging, then production (the promotion order).
_PROMOTION_ORDER = case(
    {t.value: i for i, t in enumerate(EnvironmentType)}, value=Environment.environment_type
)


def add_all(
    db: Session, workspace_id: uuid.UUID, environments: Iterable[Environment]
) -> list[Environment]:
    rows = list(environments)
    if any(row.workspace_id != workspace_id for row in rows):
        raise ValueError("environment belongs to another workspace")
    db.add_all(rows)
    db.flush()
    return rows


def get(db: Session, workspace_id: uuid.UUID, environment_id: uuid.UUID) -> Environment | None:
    return db.scalar(
        select(Environment).where(
            Environment.workspace_id == workspace_id, Environment.id == environment_id
        )
    )


def lock(db: Session, workspace_id: uuid.UUID, environment_id: uuid.UUID) -> None:
    """Take the environment row's ``FOR UPDATE`` lock without loading it into the session."""
    db.execute(
        select(Environment.id)
        .where(Environment.workspace_id == workspace_id, Environment.id == environment_id)
        .with_for_update()
    )


def list_for_application(
    db: Session, workspace_id: uuid.UUID, application_id: uuid.UUID
) -> Sequence[Environment]:
    return db.scalars(
        select(Environment)
        .where(
            Environment.workspace_id == workspace_id,
            Environment.application_id == application_id,
        )
        .order_by(_PROMOTION_ORDER)
        # Fresh values even for rows already in the session (callers read them under a lock).
        .execution_options(populate_existing=True)
    ).all()
