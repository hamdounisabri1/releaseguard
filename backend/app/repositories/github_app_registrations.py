"""Data access for ``github_app_registrations`` (the manifest flow, ADR-0009).

Unscoped on purpose: the GitHub App belongs to the installation, not a workspace (see
``UNSCOPED_REPOSITORIES`` in ``tests/test_scoping.py``). Never commits.
"""

import uuid
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.integrations import GitHubAppRegistration, GitHubAppRegistrationStatus

_AWAITING = GitHubAppRegistrationStatus.AWAITING_CALLBACK.value
_CONVERTING = GitHubAppRegistrationStatus.CONVERTING.value


def add(db: Session, row: GitHubAppRegistration) -> GitHubAppRegistration:
    db.add(row)
    db.flush()
    return row


def supersede_awaiting(db: Session) -> None:
    """A new start replaces the earlier runs still waiting for their callback."""
    db.execute(
        update(GitHubAppRegistration)
        .where(GitHubAppRegistration.status == _AWAITING)
        .values(
            status=GitHubAppRegistrationStatus.FAILED.value,
            failure_reason="superseded",
            state_hash=None,
            updated_at=func.now(),
        )
    )


def claim_state(
    db: Session, session_id: uuid.UUID, state_hash: bytes, code: str, now: datetime
) -> uuid.UUID | None:
    """Use up the state: one atomic UPDATE, so a replay (or another session) gets nothing."""
    return db.scalar(
        update(GitHubAppRegistration)
        .where(
            GitHubAppRegistration.status == _AWAITING,
            GitHubAppRegistration.session_id == session_id,
            GitHubAppRegistration.state_hash == state_hash,
            GitHubAppRegistration.state_expires_at > now,
        )
        .values(
            status=_CONVERTING,
            code=code,
            state_hash=None,
            updated_at=func.now(),
        )
        .returning(GitHubAppRegistration.id)
    )


def spend_state(
    db: Session, session_id: uuid.UUID, state_hash: bytes, reason: str, now: datetime
) -> uuid.UUID | None:
    """Use up the state without converting (another registration holds ``converting``): the
    row closes as failed, so a later replay of the same state finds nothing."""
    return db.scalar(
        update(GitHubAppRegistration)
        .where(
            GitHubAppRegistration.status == _AWAITING,
            GitHubAppRegistration.session_id == session_id,
            GitHubAppRegistration.state_hash == state_hash,
            GitHubAppRegistration.state_expires_at > now,
        )
        .values(
            status=GitHubAppRegistrationStatus.FAILED.value,
            failure_reason=reason,
            state_hash=None,
            updated_at=func.now(),
        )
        .returning(GitHubAppRegistration.id)
    )


def is_converting(db: Session) -> bool:
    return (
        db.scalar(
            select(GitHubAppRegistration.id)
            .where(GitHubAppRegistration.status == _CONVERTING)
            .limit(1)
        )
        is not None
    )


def latest(db: Session) -> GitHubAppRegistration | None:
    return db.scalars(
        select(GitHubAppRegistration)
        .order_by(GitHubAppRegistration.created_at.desc(), GitHubAppRegistration.id)
        .limit(1)
        .execution_options(populate_existing=True)
    ).first()


def get_for_update(db: Session, registration_id: uuid.UUID) -> GitHubAppRegistration | None:
    return db.scalars(
        select(GitHubAppRegistration)
        .where(GitHubAppRegistration.id == registration_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def finish(
    db: Session,
    row: GitHubAppRegistration,
    status: GitHubAppRegistrationStatus,
    *,
    failure_reason: str | None = None,
    app_slug: str | None = None,
) -> None:
    """Close a registration; the manifest code never outlives the conversion."""
    row.status = status.value
    row.failure_reason = failure_reason
    row.app_slug = app_slug
    row.code = None
    row.state_hash = None
    row.updated_at = func.now()
    db.flush()
