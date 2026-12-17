"""AI release notes, always scoped to one workspace. Append-only: a trigger refuses UPDATE and
DELETE, so this module only inserts and reads (plus the lookups the notes job needs).
"""

import uuid
from typing import Literal, get_args

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AIReleaseNotes, Application, Release
from app.models.enums import AIReportStatus
from app.schemas.ai import ReleaseNotes
from app.services.ai.providers import AIErrorCode

INVALID_OUTPUT = "invalid_output"
NotesErrorCode = AIErrorCode | Literal["invalid_output"]
NOTES_ERROR_CODES = frozenset((*get_args(AIErrorCode), INVALID_OUTPUT))


def insert_notes(
    db: Session,
    workspace_id: uuid.UUID,
    *,
    release_id: uuid.UUID,
    provider: str,
    model_id: str,
    analysis_version: int,
    notes: ReleaseNotes | None,
    error_code: NotesErrorCode | None = None,
) -> AIReleaseNotes:
    """Store validated notes as is, or, with ``notes=None``, an ``unavailable`` row.

    The unavailable row keeps every result column NULL (the CHECK requires it) and a reason code
    (``error_code``, default ``invalid_output``). A release of another workspace fails the
    composite foreign key. An unknown ``error_code``, or one given with notes, raises
    ``ValueError`` before anything is written.
    """
    if error_code is not None and (notes is not None or error_code not in NOTES_ERROR_CODES):
        raise ValueError("error_code must be a known reason code, and only without notes")
    if notes is None:
        row = AIReleaseNotes(
            workspace_id=workspace_id,
            release_id=release_id,
            status=AIReportStatus.UNAVAILABLE.value,
            error_code=error_code or INVALID_OUTPUT,
            model_provider=provider,
            model_id=model_id,
            analysis_version=analysis_version,
            title=None,
            summary=None,
            highlights_json=None,
        )
    else:
        row = AIReleaseNotes(
            workspace_id=workspace_id,
            release_id=release_id,
            status=AIReportStatus.OK.value,
            error_code=None,
            model_provider=provider,
            model_id=model_id,
            analysis_version=analysis_version,
            title=notes.title,
            summary=notes.summary,
            highlights_json=list(notes.highlights),
        )
    db.add(row)
    db.flush()
    return row


def latest_for_release(
    db: Session, workspace_id: uuid.UUID, release_id: uuid.UUID
) -> AIReleaseNotes | None:
    """The release's newest notes row (``ok`` or ``unavailable``), or ``None`` when it has none."""
    return db.scalar(
        select(AIReleaseNotes)
        .where(
            AIReleaseNotes.workspace_id == workspace_id,
            AIReleaseNotes.release_id == release_id,
        )
        .order_by(AIReleaseNotes.created_at.desc())
        .limit(1)
    )


def get_release_with_application(
    db: Session, workspace_id: uuid.UUID, release_id: uuid.UUID
) -> tuple[Release, str] | None:
    """The release and its application's name, or ``None`` outside the workspace."""
    row = db.execute(
        select(Release, Application.name)
        .join(
            Application,
            (Application.id == Release.application_id)
            & (Application.workspace_id == Release.workspace_id),
        )
        .where(Release.workspace_id == workspace_id, Release.id == release_id)
    ).first()
    return None if row is None else (row[0], row[1])


def previous_release(db: Session, workspace_id: uuid.UUID, release: Release) -> Release | None:
    """The release registered just before ``release`` for the same application (same
    workspace), or ``None`` for the first one."""
    return db.scalar(
        select(Release)
        .where(
            Release.workspace_id == workspace_id,
            Release.application_id == release.application_id,
            Release.id != release.id,
            (Release.created_at < release.created_at)
            | ((Release.created_at == release.created_at) & (Release.id < release.id)),
        )
        .order_by(Release.created_at.desc(), Release.id.desc())
        .limit(1)
    )
