"""Releases, always scoped to one workspace."""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Release


def add(db: Session, workspace_id: uuid.UUID, release: Release) -> Release:
    if release.workspace_id != workspace_id:
        raise ValueError("release belongs to another workspace")
    db.add(release)
    db.flush()
    return release


def get(db: Session, workspace_id: uuid.UUID, release_id: uuid.UUID) -> Release | None:
    return db.scalar(
        select(Release).where(Release.workspace_id == workspace_id, Release.id == release_id)
    )


def get_for_update(db: Session, workspace_id: uuid.UUID, release_id: uuid.UUID) -> Release | None:
    """Like ``get``, holding a ``FOR NO KEY UPDATE`` lock until the transaction ends. It
    serializes concurrent requests for the same release, yet doesn't make the foreign-key checks
    of deployment inserts (which take ``FOR KEY SHARE``) wait."""
    return db.scalar(
        select(Release)
        .where(Release.workspace_id == workspace_id, Release.id == release_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )


def get_by_version(
    db: Session, workspace_id: uuid.UUID, application_id: uuid.UUID, version: str
) -> Release | None:
    return db.scalar(
        select(Release).where(
            Release.workspace_id == workspace_id,
            Release.application_id == application_id,
            Release.version == version,
        )
    )


def list_page(
    db: Session, workspace_id: uuid.UUID, application_id: uuid.UUID, *, offset: int, limit: int
) -> tuple[Sequence[Release], int]:
    """One page of an application's releases, newest first, plus the total count."""
    condition = (Release.workspace_id == workspace_id) & (Release.application_id == application_id)
    total = db.scalar(select(func.count()).select_from(Release).where(condition)) or 0
    items = db.scalars(
        select(Release)
        .where(condition)
        .order_by(Release.created_at.desc(), Release.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return items, total


def exists_for_application(db: Session, workspace_id: uuid.UUID, application_id: uuid.UUID) -> bool:
    """Whether the application has any release."""
    return (
        db.scalar(
            select(Release.id)
            .where(Release.workspace_id == workspace_id, Release.application_id == application_id)
            .limit(1)
        )
        is not None
    )
