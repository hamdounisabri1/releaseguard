"""Setup pull requests (SCRUM-119), always scoped to one workspace."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import SetupPullRequest


def add(db: Session, workspace_id: uuid.UUID, row: SetupPullRequest) -> SetupPullRequest:
    if row.workspace_id != workspace_id:
        raise ValueError("setup pull request belongs to another workspace")
    db.add(row)
    db.flush()
    return row


def get(db: Session, workspace_id: uuid.UUID, setup_id: uuid.UUID) -> SetupPullRequest | None:
    return db.scalar(
        select(SetupPullRequest).where(
            SetupPullRequest.workspace_id == workspace_id, SetupPullRequest.id == setup_id
        )
    )


def get_for_update(
    db: Session, workspace_id: uuid.UUID, setup_id: uuid.UUID
) -> SetupPullRequest | None:
    """Like ``get``, holding a row lock until the transaction ends."""
    return db.scalar(
        select(SetupPullRequest)
        .where(SetupPullRequest.workspace_id == workspace_id, SetupPullRequest.id == setup_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def get_for_application(
    db: Session, workspace_id: uuid.UUID, application_id: uuid.UUID, *, for_update: bool = False
) -> SetupPullRequest | None:
    """The application's setup pull request (at most one, by the unique key)."""
    statement = select(SetupPullRequest).where(
        SetupPullRequest.workspace_id == workspace_id,
        SetupPullRequest.application_id == application_id,
    )
    if for_update:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return db.scalar(statement)
