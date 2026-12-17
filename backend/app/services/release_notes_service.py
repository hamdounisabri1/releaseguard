"""The ``ai_release_notes`` job's data side (SCRUM-141): what to send to the model for a release,
and how to store the outcome.

Read-only towards the release: the only write is one ``ai_release_notes`` row. The evidence is
built from stored rows only (the release, its application's name, the previous release and the
notes CI sent); nothing is fetched from GitHub, and every field is redacted and cut by the prompt
builder before it reaches the model.
"""

import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.permissions import Capability
from app.repositories import ai_release_notes as notes_repository
from app.repositories import jobs as job_repository
from app.repositories import releases as release_repository
from app.repositories.ai_release_notes import NotesErrorCode
from app.schemas.ai import AIReleaseNotesOut, ReleaseNotes, ReleaseNotesViewOut
from app.schemas.jobs import JobKind, ReleaseJobPayload
from app.services.ai.prompts import RELEASE_NOTES_VERSION, ReleaseNotesEvidence
from app.services.ai.service import AIResult
from app.services.ai_analysis_service import AIDisabledError
from app.services.audit import AuditTarget, record_audit
from app.services.auth_service import Principal
from app.services.authz import ensure_can, found
from app.services.jobs import enqueue


def prepare_notes(
    db: Session, workspace_id: uuid.UUID, release_id: uuid.UUID
) -> ReleaseNotesEvidence | None:
    """What to summarise, or ``None`` when the release is gone or not in this workspace (the job
    then does nothing)."""
    row = notes_repository.get_release_with_application(db, workspace_id, release_id)
    if row is None:
        return None
    release, application_name = row
    previous = notes_repository.previous_release(db, workspace_id, release)
    return ReleaseNotesEvidence(
        application=application_name,
        version=release.version,
        previous_version=previous.version if previous is not None else "",
        commit_sha=release.commit_sha,
        previous_commit_sha=previous.commit_sha if previous is not None else "",
        branch=release.branch or "",
        notes=release.release_notes or "",
        commits=(),
    )


def record_result(
    db: Session,
    workspace_id: uuid.UUID,
    release_id: uuid.UUID,
    result: AIResult[ReleaseNotes],
) -> None:
    """Store the model's answer: ``ok``, or ``unavailable`` with the reason the result carries."""
    code = None if result.value is not None else result.error_code
    notes_repository.insert_notes(
        db,
        workspace_id,
        release_id=release_id,
        provider=result.provider,
        model_id=result.model_id,
        analysis_version=result.version,
        notes=result.value,
        error_code=code,  # type: ignore[arg-type]  # validated by insert_notes
    )


def notes_since(
    db: Session, workspace_id: uuid.UUID, release_id: uuid.UUID, since: datetime | None
) -> bool:
    """Whether the release has a notes row written at or after ``since`` (the job's creation):
    an earlier attempt of the same job, cancelled at its lease after its write committed, already
    stored one. The job then neither asks the model again nor, once dead, stores an
    ``unavailable`` row on top of it. ``None`` (unknown) is never reported."""
    if since is None:
        return False
    row = notes_repository.latest_for_release(db, workspace_id, release_id)
    return row is not None and row.created_at >= since


def record_unavailable(
    db: Session,
    workspace_id: uuid.UUID,
    release_id: uuid.UUID,
    *,
    provider: str,
    model_id: str,
    code: NotesErrorCode,
) -> None:
    """An ``unavailable`` row with no model answer (the job died)."""
    notes_repository.insert_notes(
        db,
        workspace_id,
        release_id=release_id,
        provider=provider,
        model_id=model_id,
        analysis_version=RELEASE_NOTES_VERSION,
        notes=None,
        error_code=code,
    )


# --- API side (SCRUM-142): read the newest draft, ask for a new one ---------------------------


def _ai_enabled() -> bool:
    return get_settings().ai_enabled


def _job_prefix(release_id: uuid.UUID) -> str:
    # Every job the POST enqueues is `ai_release_notes:<release_id>:<uuid>`.
    return f"{JobKind.AI_RELEASE_NOTES.value}:{release_id}"


def _view(db: Session, workspace_id: uuid.UUID, release_id: uuid.UUID) -> ReleaseNotesViewOut:
    row = notes_repository.latest_for_release(db, workspace_id, release_id)
    return ReleaseNotesViewOut(
        enabled=_ai_enabled(),
        in_progress=job_repository.has_open(
            db, workspace_id, JobKind.AI_RELEASE_NOTES.value, _job_prefix(release_id)
        ),
        notes=AIReleaseNotesOut.from_row(row) if row is not None else None,
    )


def get_release_notes(
    db: Session, principal: Principal, release_id: uuid.UUID
) -> ReleaseNotesViewOut:
    """The release's newest AI notes draft and whether a new one is on its way (Viewer)."""
    ensure_can(principal, Capability.VIEW)
    found(release_repository.get(db, principal.workspace_id, release_id))
    return _view(db, principal.workspace_id, release_id)


def request_release_notes(
    db: Session, principal: Principal, release_id: uuid.UUID
) -> ReleaseNotesViewOut:
    """Queue one ``ai_release_notes`` job for a release (Admin, Developer). Refusals (no
    permission, unknown release, AI off) write nothing. The release row is then locked, which
    serializes concurrent requests: while a job is pending or running nothing is queued and the
    current view is returned. Never calls the model: the worker does.
    """
    ensure_can(principal, Capability.REGISTER_RELEASES)
    workspace_id = principal.workspace_id
    found(release_repository.get(db, workspace_id, release_id))
    if not _ai_enabled():
        raise AIDisabledError
    found(release_repository.get_for_update(db, workspace_id, release_id))
    prefix = _job_prefix(release_id)
    if not job_repository.has_open(db, workspace_id, JobKind.AI_RELEASE_NOTES.value, prefix):
        enqueue(
            db,
            workspace_id,
            JobKind.AI_RELEASE_NOTES,
            ReleaseJobPayload(release_id=release_id),
            # A done or dead job keeps its key, so each request needs its own.
            dedupe_key=f"{prefix}:{uuid.uuid4().hex}",
        )
        record_audit(
            db,
            principal.actor,
            "release.ai_notes_requested",
            AuditTarget("release", release_id),
            {},
        )
    db.commit()
    return _view(db, workspace_id, release_id)
