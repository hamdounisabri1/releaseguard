"""The Prometheus text for ``GET /metrics`` (SCRUM-98), read from Postgres at scrape time.

Labels are enum values only: never a workspace, application, user or URL. Every known label
value is emitted, 0 included, so a dashboard shows an empty queue as 0 and not as "No data".
"""

from datetime import UTC, datetime

from prometheus_client import CollectorRegistry, Gauge, generate_latest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.errors import ServiceUnavailableError
from app.core.logging import get_logger
from app.models.enums import DeploymentStatus, HealthStatus, JobStatus
from app.repositories import metrics as metrics_repository
from app.repositories import system_status as status_repository
from app.schemas.jobs import JobKind

logger = get_logger(__name__)

# A stored kind this version doesn't know (left by another release) is counted under this label.
OTHER_KIND = "other"


def render_metrics(db: Session, *, now: datetime | None = None) -> bytes:
    """Raise ``ServiceUnavailableError`` when the database can't be read."""
    now = now or datetime.now(UTC)
    # A registry per call: the values are a snapshot of the database, not process counters.
    registry = CollectorRegistry()
    try:
        _deployments(db, registry)
        _environments(db, registry)
        _jobs(db, registry, now)
        _worker(db, registry, now)
    except SQLAlchemyError as exc:
        # The class name only: database messages can echo row values or the connection string.
        logger.warning("metrics_unavailable", error=type(exc).__name__)
        raise ServiceUnavailableError() from None
    return generate_latest(registry)


def _deployments(db: Session, registry: CollectorRegistry) -> None:
    gauge = Gauge(
        "releaseguard_deployments", "Deployments by status.", ["status"], registry=registry
    )
    counts = metrics_repository.deployment_counts(db)
    for status in DeploymentStatus:
        gauge.labels(status=status.value).set(counts.get(status.value, 0))


def _environments(db: Session, registry: CollectorRegistry) -> None:
    gauge = Gauge(
        "releaseguard_environments",
        "Environments by health status.",
        ["health_status"],
        registry=registry,
    )
    counts = metrics_repository.environment_health_counts(db)
    for health in HealthStatus:
        gauge.labels(health_status=health.value).set(counts.get(health.value, 0))


def _jobs(db: Session, registry: CollectorRegistry, now: datetime) -> None:
    jobs = Gauge(
        "releaseguard_jobs", "Jobs by kind and status.", ["kind", "status"], registry=registry
    )
    for kind in JobKind:
        for status in JobStatus:
            jobs.labels(kind=kind.value, status=status.value).set(0)
    known = {kind.value for kind in JobKind}
    for stored_kind, job_status, count in metrics_repository.job_counts(db):
        label = stored_kind if stored_kind in known else OTHER_KIND
        jobs.labels(kind=label, status=job_status).inc(count)

    due_since = metrics_repository.oldest_due_job_run_after(db, now)
    Gauge(
        "releaseguard_oldest_due_job_age_seconds",
        "How long the longest-waiting due job has been pending; 0 when none is due.",
        registry=registry,
    ).set((now - due_since).total_seconds() if due_since else 0)


def _worker(db: Session, registry: CollectorRegistry, now: datetime) -> None:
    beat = status_repository.latest_heartbeat(db)
    # Created only with a heartbeat: an unlabelled gauge would otherwise report 0, "just seen".
    if beat is not None:
        Gauge(
            "releaseguard_worker_last_seen_age_seconds",
            "Seconds since the latest worker heartbeat.",
            registry=registry,
        ).set(max((now - beat.last_seen_at).total_seconds(), 0))
