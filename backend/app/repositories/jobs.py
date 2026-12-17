"""Enqueueing jobs inside the caller's transaction (the outbox, ADR-0004)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.models import Job
from app.models.enums import JobStatus
from app.schemas.jobs import JobKind


def add(
    db: Session,
    workspace_id: uuid.UUID,
    *,
    kind: str,
    payload: dict[str, Any],
    dedupe_key: str | None,
    run_after: datetime | None,
    max_attempts: int,
) -> uuid.UUID | None:
    """Insert a pending job; ``None`` when a job with the same ``dedupe_key`` already exists.

    ``created_at`` is the insert's own clock (``clock_timestamp()``), not the transaction's start
    (``now()``): the AI jobs skip when a result row was written at or after it, and a row an
    earlier job committed while this transaction waited (on a lock, say) must count as older."""
    values: dict[str, Any] = {
        "created_at": func.clock_timestamp(),
        "workspace_id": workspace_id,
        "kind": kind,
        "payload": payload,
        "dedupe_key": dedupe_key,
        "max_attempts": max_attempts,
    }
    if run_after is not None:
        values["run_after"] = run_after
    statement = (
        insert(Job)
        .values(**values)
        .on_conflict_do_nothing(index_elements=[Job.dedupe_key])
        .returning(Job.id)
    )
    return db.scalar(statement)


LOCK_NOT_AVAILABLE = "55P03"


class JobLockedError(Exception):
    """Another transaction holds the job's row lock: a worker is claiming, running or giving up
    on it."""


def lock_dispatch_job(db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID) -> Job | None:
    """The deployment's dispatch job, row-locked until the transaction ends; ``None`` when there
    is none. ``NOWAIT``: a job whose row another transaction holds raises ``JobLockedError``.

    Waiting would deadlock: callers hold the deployment's lock, and the worker's give-up path
    (``bury`` then ``on_dead`` → ``fail_dispatch``) locks the job first, then the deployment. Not
    SKIP LOCKED either, which would read a held job as no job. The lock attempt runs in a
    savepoint, so the caller's transaction stays usable after a refusal.
    """
    try:
        with db.begin_nested():
            return db.scalar(
                select(Job)
                .where(
                    Job.workspace_id == workspace_id,
                    Job.dedupe_key == f"{JobKind.DISPATCH_DEPLOYMENT}:{deployment_id}",
                )
                .with_for_update(nowait=True)
                .execution_options(populate_existing=True)
            )
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) == LOCK_NOT_AVAILABLE:
            raise JobLockedError() from None
        raise


def has_open(db: Session, workspace_id: uuid.UUID, kind: str, dedupe_prefix: str) -> bool:
    """Whether a job of ``kind`` that is still ``pending`` **or** ``running`` has a dedupe key
    starting with ``dedupe_prefix``. Unlike ``has_pending``, a running job counts: its result is
    still to come, so asking again would only repeat the work.
    """
    return (
        db.scalar(
            select(Job.id)
            .where(
                Job.workspace_id == workspace_id,
                Job.kind == kind,
                Job.status.in_((JobStatus.PENDING.value, JobStatus.RUNNING.value)),
                Job.dedupe_key.startswith(dedupe_prefix, autoescape=True),
            )
            .limit(1)
        )
        is not None
    )


def has_pending(db: Session, workspace_id: uuid.UUID, kind: str, dedupe_prefix: str) -> bool:
    """Whether a not-yet-started job of ``kind`` whose dedupe key starts with ``dedupe_prefix``
    exists for the workspace (a job that is running already read its input, so it doesn't count).
    """
    return (
        db.scalar(
            select(Job.id)
            .where(
                Job.workspace_id == workspace_id,
                Job.kind == kind,
                Job.status == JobStatus.PENDING.value,
                Job.dedupe_key.startswith(dedupe_prefix, autoescape=True),
            )
            .limit(1)
        )
        is not None
    )
