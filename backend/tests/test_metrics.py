"""``GET /metrics``: deployment, environment, job and worker gauges (SCRUM-98).

The other half of the failure path, that Caddy never publishes the route, is in
``infra/tests/test_monitoring.py``.
"""

import io
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from httpx import AsyncClient
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy.orm import Session

from app.core.logging import configure_logging
from app.models.enums import ApplicationStatus, DeploymentStatus, HealthStatus, JobStatus
from app.models.integrations import WorkerHeartbeat
from app.models.jobs import Job
from app.schemas.jobs import JobKind
from app.services.metrics_service import OTHER_KIND
from tests.conftest import build_app, client_for
from tests.factories import make_deployment, make_pipeline

Samples = dict[tuple[str, frozenset[tuple[str, str]]], float]


async def _scrape(client: AsyncClient) -> tuple[Samples, str]:
    response = await client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain; version=")
    samples = {
        (sample.name, frozenset(sample.labels.items())): sample.value
        for family in text_string_to_metric_families(response.text)
        for sample in family.samples
    }
    return samples, response.text


def _value(samples: Samples, name: str, **labels: str) -> float:
    return samples[(name, frozenset(labels.items()))]


def _job(kind: str, status: JobStatus, *, run_after: datetime) -> Job:
    return Job(kind=kind, payload={}, status=status, run_after=run_after)


async def test_counts_cover_every_workspace_and_name_none(
    db: Session, db_client: AsyncClient
) -> None:
    first = make_pipeline(db)
    second = make_pipeline(db)
    make_deployment(db, first.release, first.environment, status=DeploymentStatus.QUEUED)
    make_deployment(db, first.release, first.environment, status=DeploymentStatus.FAILED)
    make_deployment(db, second.release, second.environment, status=DeploymentStatus.FAILED)
    second.environment.health_status = HealthStatus.UNHEALTHY
    db.flush()

    samples, body = await _scrape(db_client)

    assert _value(samples, "releaseguard_deployments", status="queued") == 1
    assert _value(samples, "releaseguard_deployments", status="failed") == 2
    assert _value(samples, "releaseguard_environments", health_status="unhealthy") == 1
    assert _value(samples, "releaseguard_environments", health_status="unknown") == 1
    for pipeline in (first, second):
        for private in (
            pipeline.workspace.slug,
            pipeline.workspace.name,
            str(pipeline.workspace.id),
            pipeline.application.name,
            str(pipeline.application.id),
            pipeline.application.repository_name,
        ):
            assert str(private) not in body


async def test_an_archived_application_leaves_the_environment_health_counts(
    db: Session, db_client: AsyncClient
) -> None:
    active = make_pipeline(db)
    archived = make_pipeline(db)
    active.environment.health_status = HealthStatus.HEALTHY
    archived.environment.health_status = HealthStatus.UNHEALTHY
    archived.application.status = ApplicationStatus.ARCHIVED
    db.flush()

    samples, _ = await _scrape(db_client)

    assert _value(samples, "releaseguard_environments", health_status="healthy") == 1
    assert _value(samples, "releaseguard_environments", health_status="unhealthy") == 0


async def test_an_empty_installation_reports_every_value_as_zero(db_client: AsyncClient) -> None:
    samples, _ = await _scrape(db_client)

    for status in DeploymentStatus:
        assert _value(samples, "releaseguard_deployments", status=status.value) == 0
    for health in HealthStatus:
        assert _value(samples, "releaseguard_environments", health_status=health.value) == 0
    for kind in JobKind:
        for job_status in JobStatus:
            assert (
                _value(samples, "releaseguard_jobs", kind=kind.value, status=job_status.value) == 0
            )
    assert _value(samples, "releaseguard_oldest_due_job_age_seconds") == 0
    # No worker has ever reported: absent, not "seen 0 seconds ago".
    assert ("releaseguard_worker_last_seen_age_seconds", frozenset()) not in samples


async def test_the_job_queue_shows_overdue_and_dead_jobs(
    db: Session, db_client: AsyncClient
) -> None:
    now = datetime.now(UTC)
    kind = JobKind.DISPATCH_DEPLOYMENT
    db.add_all(
        [
            _job(kind, JobStatus.PENDING, run_after=now - timedelta(minutes=10)),
            _job(kind, JobStatus.PENDING, run_after=now - timedelta(minutes=1)),
            # Neither is waiting: one isn't due yet, the other has given up.
            _job(kind, JobStatus.PENDING, run_after=now + timedelta(hours=1)),
            _job(kind, JobStatus.DEAD, run_after=now - timedelta(days=1)),
            _job("removed.kind", JobStatus.DEAD, run_after=now),
            _job("another.old_kind", JobStatus.DEAD, run_after=now),
        ]
    )
    db.flush()

    samples, body = await _scrape(db_client)

    assert _value(samples, "releaseguard_jobs", kind=kind.value, status="pending") == 3
    assert _value(samples, "releaseguard_jobs", kind=kind.value, status="dead") == 1
    assert _value(samples, "releaseguard_jobs", kind=OTHER_KIND, status="dead") == 2
    assert "removed.kind" not in body
    assert 600 <= _value(samples, "releaseguard_oldest_due_job_age_seconds") < 660


async def test_the_worker_age_comes_from_the_latest_heartbeat(
    db: Session, db_client: AsyncClient
) -> None:
    now = datetime.now(UTC)
    for worker_id, age in (("old:1:1", 3600), ("new:2:2", 30)):
        beat = now - timedelta(seconds=age)
        db.add(WorkerHeartbeat(worker_id=worker_id, started_at=beat, last_seen_at=beat))
    db.flush()

    samples, body = await _scrape(db_client)

    assert 30 <= _value(samples, "releaseguard_worker_last_seen_age_seconds") < 90
    assert "new:2:2" not in body


async def test_an_unreachable_database_is_503_with_no_detail() -> None:
    app: FastAPI = build_app(database_url="postgresql+psycopg://nobody:secretpw@127.0.0.1:1/none")
    stream = io.StringIO()
    configure_logging("INFO", stream=stream)

    async with client_for(app) as client:
        response = await client.get("/metrics")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "not_ready"
    assert "releaseguard_" not in response.text
    for private in ("secretpw", "nobody", "psycopg"):
        assert private not in response.text
    assert "secretpw" not in stream.getvalue()


async def test_metrics_is_not_part_of_the_api_contract(db_app: FastAPI) -> None:
    paths = db_app.openapi()["paths"]

    assert "/metrics" not in paths
    assert not any(path.endswith("/metrics") for path in paths)
