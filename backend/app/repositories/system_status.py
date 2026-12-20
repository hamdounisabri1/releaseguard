"""Data access for ``worker_heartbeats`` (SCRUM-131) and the instance-level facts of
``GET /system/status`` (SCRUM-144): the newest webhook delivery and the migration revision.

Unscoped on purpose: a worker process belongs to the installation, not a workspace (see
``UNSCOPED_REPOSITORIES`` in ``tests/test_scoping.py``). Never commits.
"""

from datetime import datetime

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.integrations import WebhookDelivery, WorkerHeartbeat


def upsert_heartbeat(db: Session, worker_id: str, *, started_at: datetime, now: datetime) -> None:
    """Insert the worker's row, or move its ``last_seen_at`` on."""
    statement = insert(WorkerHeartbeat).values(
        worker_id=worker_id, started_at=started_at, last_seen_at=now
    )
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[WorkerHeartbeat.worker_id],
            set_={"last_seen_at": statement.excluded.last_seen_at},
        )
    )


def record_github(
    db: Session, worker_id: str, *, status: str, reason: str | None, now: datetime
) -> None:
    """Store the result of the worker's last GitHub reachability check (a code, never text)."""
    db.execute(
        update(WorkerHeartbeat)
        .where(WorkerHeartbeat.worker_id == worker_id)
        .values(github_status=status, github_reason=reason, github_checked_at=now)
    )


def latest_heartbeat(db: Session) -> WorkerHeartbeat | None:
    """The row that was seen most recently, if any worker ever reported."""
    return db.scalars(
        select(WorkerHeartbeat)
        .order_by(WorkerHeartbeat.last_seen_at.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    ).first()


def last_delivery_at(db: Session) -> datetime | None:
    """When the newest webhook delivery was stored (each one passed the HMAC check)."""
    return db.scalars(select(func.max(WebhookDelivery.received_at))).one()


def current_revision(db: Session) -> str | None:
    """The migration revision the database is at (``None`` when never migrated)."""
    return db.execute(text("SELECT version_num FROM alembic_version")).scalar()


def prune_heartbeats(db: Session, *, before: datetime) -> int:
    """Delete rows not seen since ``before`` (a stopped or replaced worker)."""
    result = db.execute(delete(WorkerHeartbeat).where(WorkerHeartbeat.last_seen_at < before))
    return int(getattr(result, "rowcount", 0) or 0)
