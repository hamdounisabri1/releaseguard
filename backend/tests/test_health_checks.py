"""Scheduled health checks (SCRUM-68): the ``health_checks_due`` sweep, the ``health.check`` job,
the threshold rule and the append-only ``health_checks`` table. Real Postgres, respx for the
request, a fake resolver (no DNS) and a frozen clock.
"""

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.core.ssrf import Resolver
from app.models import Application, AuditLog, Environment, HealthCheck, Job
from app.models.enums import (
    ApplicationStatus,
    DeploymentStatus,
    HealthCheckKind,
    HealthCheckOutcome,
    HealthStatus,
    JobStatus,
)
from app.repositories import health_checks as health_check_repository
from app.schemas.jobs import HealthCheckPayload, JobKind
from app.services import health_check_service
from app.services.jobs import enqueue
from app.worker.handlers.health import scheduled_check_spec
from app.worker.runner import ClaimedJob, JobContext
from app.worker.sweeps import retention
from tests.factories import (
    make_application,
    make_deployment,
    make_environment,
    make_release,
    make_workspace,
)
from tests.snapshots import table_counts

NOW = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
URL = "https://health.example.com/ready"
PUBLIC = "93.184.216.34"
# The guard connects to the address it resolved, so that is the URL the request carries.
PINNED = f"https://{PUBLIC}/ready"


def _public(host: str, port: int) -> list[str]:
    return [PUBLIC]


def _private(host: str, port: int) -> list[str]:
    return ["10.0.0.5"]


def _environment(db: Session, *, url: str | None = URL, threshold: int = 3) -> Environment:
    workspace = make_workspace(db)
    environment = make_environment(db, make_application(db, workspace))
    environment.health_url = url
    environment.failure_threshold = threshold
    db.flush()
    return environment


def _jobs(db: Session, environment: Environment) -> list[Job]:
    return list(
        db.scalars(
            select(Job).where(
                Job.kind == JobKind.HEALTH_CHECK,
                Job.payload["environment_id"].astext == str(environment.id),
            )
        )
    )


async def _run_check(
    db: Session, environment: Environment, *, now: datetime = NOW, resolver: Resolver = _public
) -> None:
    spec = scheduled_check_spec(allow_private=False, resolver=resolver)
    job = ClaimedJob(
        id=uuid.uuid4(),
        kind=JobKind.HEALTH_CHECK,
        workspace_id=environment.workspace_id,
        payload=HealthCheckPayload(environment_id=environment.id).model_dump(mode="json"),
        attempt=1,
        max_attempts=1,
    )
    await spec.handler(JobContext(job=job, session=lambda: nullcontext(db), now=now))


def _rows(db: Session, environment: Environment) -> list[HealthCheck]:
    return list(
        db.scalars(
            select(HealthCheck)
            .where(HealthCheck.environment_id == environment.id)
            .order_by(HealthCheck.checked_at)
        )
    )


# --- the sweep -----------------------------------------------------------------------------


def test_due_environment_gets_one_job_and_its_next_check_moves(db: Session) -> None:
    environment = _environment(db)

    assert health_check_service.schedule_due_checks(db, NOW) == 1

    assert len(_jobs(db, environment)) == 1
    assert environment.next_check_at == NOW + timedelta(seconds=environment.check_interval_seconds)


def test_second_sweep_in_the_same_window_enqueues_nothing(db: Session) -> None:
    environment = _environment(db)
    health_check_service.schedule_due_checks(db, NOW)

    assert health_check_service.schedule_due_checks(db, NOW + timedelta(seconds=5)) == 0

    assert len(_jobs(db, environment)) == 1


@pytest.mark.parametrize("finished", [JobStatus.DONE, JobStatus.DEAD])
def test_environment_is_due_again_after_its_interval_once_the_last_job_finished(
    db: Session, finished: JobStatus
) -> None:
    environment = _environment(db)
    health_check_service.schedule_due_checks(db, NOW)
    _jobs(db, environment)[0].status = finished.value
    db.flush()
    later = NOW + timedelta(seconds=environment.check_interval_seconds)

    assert health_check_service.schedule_due_checks(db, later) == 1

    assert len(_jobs(db, environment)) == 2


@pytest.mark.parametrize("open_status", [JobStatus.PENDING, JobStatus.RUNNING])
def test_no_new_job_while_the_previous_check_is_pending_or_running(
    db: Session, open_status: JobStatus
) -> None:
    environment = _environment(db)
    health_check_service.schedule_due_checks(db, NOW)
    _jobs(db, environment)[0].status = open_status.value
    db.flush()
    later = NOW + timedelta(seconds=environment.check_interval_seconds)

    assert health_check_service.schedule_due_checks(db, later) == 0

    assert len(_jobs(db, environment)) == 1
    # The schedule still moves on, so the next sweep after the job finishes isn't a burst.
    assert environment.next_check_at == later + timedelta(
        seconds=environment.check_interval_seconds
    )


def test_another_environments_open_job_does_not_hold_back_this_one(db: Session) -> None:
    busy = _environment(db)
    health_check_service.schedule_due_checks(db, NOW)
    other = _environment(db)

    assert health_check_service.schedule_due_checks(db, NOW + timedelta(seconds=1)) == 1

    assert len(_jobs(db, busy)) == 1
    assert len(_jobs(db, other)) == 1


def test_environment_without_a_url_is_not_scheduled(db: Session) -> None:
    environment = _environment(db, url=None)

    assert health_check_service.schedule_due_checks(db, NOW) == 0

    assert _jobs(db, environment) == []


def test_environment_not_yet_due_is_not_scheduled(db: Session) -> None:
    environment = _environment(db)
    environment.next_check_at = NOW + timedelta(seconds=30)
    db.flush()

    assert health_check_service.schedule_due_checks(db, NOW) == 0

    assert _jobs(db, environment) == []


def test_archived_application_is_not_scheduled(db: Session) -> None:
    environment = _environment(db)
    application = db.get(Application, environment.application_id)
    assert application is not None
    application.status = ApplicationStatus.ARCHIVED.value
    db.flush()

    assert health_check_service.schedule_due_checks(db, NOW) == 0

    assert _jobs(db, environment) == []


# --- the job and the threshold rule --------------------------------------------------------


@pytest.mark.anyio
async def test_a_pass_is_recorded_against_the_current_deployment(db: Session) -> None:
    environment = _environment(db)
    application = db.get(Application, environment.application_id)
    assert application is not None
    release = make_release(db, application)
    deployment = make_deployment(db, release, environment, DeploymentStatus.SUCCEEDED)
    environment.current_deployment_id = deployment.id
    environment.consecutive_failures = 2
    db.flush()

    with respx.mock:
        respx.get(PINNED).respond(200)
        await _run_check(db, environment)

    (row,) = _rows(db, environment)
    assert row.kind == HealthCheckKind.SCHEDULED
    assert row.outcome == HealthCheckOutcome.PASS
    assert row.http_status == 200
    assert row.deployment_id == deployment.id
    assert environment.health_status == HealthStatus.HEALTHY
    assert environment.consecutive_failures == 0
    assert environment.last_checked_at == NOW


@pytest.mark.anyio
async def test_one_failure_among_passes_does_not_flip_a_healthy_environment(db: Session) -> None:
    environment = _environment(db)
    with respx.mock:
        route = respx.get(PINNED)
        route.side_effect = [httpx.Response(200), httpx.Response(503), httpx.Response(200)]
        for step in range(3):
            await _run_check(db, environment, now=NOW + timedelta(seconds=60 * step))

    assert environment.health_status == HealthStatus.HEALTHY
    assert environment.consecutive_failures == 0
    assert [row.outcome for row in _rows(db, environment)] == ["pass", "fail", "pass"]
    # Only the first pass (unknown -> healthy) changed the status; the failure did not.
    changes = db.scalars(
        select(AuditLog).where(AuditLog.action == "environment.health_changed")
    ).all()
    assert [change.details_json for change in changes] == [{"from": "unknown", "to": "healthy"}]


@pytest.mark.anyio
async def test_threshold_consecutive_failures_make_it_unhealthy_with_one_audit(db: Session) -> None:
    environment = _environment(db, threshold=3)
    with respx.mock:
        respx.get(PINNED).respond(503)
        for step in range(3):
            await _run_check(db, environment, now=NOW + timedelta(seconds=60 * step))
            expected = HealthStatus.UNHEALTHY if step == 2 else HealthStatus.UNKNOWN
            assert environment.health_status == expected
        await _run_check(db, environment, now=NOW + timedelta(seconds=180))

    audits = db.scalars(
        select(AuditLog).where(AuditLog.action == "environment.health_changed")
    ).all()
    assert len(audits) == 1
    assert audits[0].target_id == environment.id
    assert audits[0].details_json == {"from": "unknown", "to": "unhealthy"}
    assert environment.consecutive_failures == 4


@pytest.mark.anyio
async def test_a_pass_after_unhealthy_recovers_and_audits(db: Session) -> None:
    environment = _environment(db, threshold=1)
    with respx.mock:
        route = respx.get(PINNED)
        route.side_effect = [httpx.Response(500), httpx.Response(200)]
        await _run_check(db, environment)
        await _run_check(db, environment, now=NOW + timedelta(seconds=60))

    assert environment.health_status == HealthStatus.HEALTHY
    details = [
        audit.details_json
        for audit in db.scalars(
            select(AuditLog)
            .where(AuditLog.action == "environment.health_changed")
            .order_by(AuditLog.created_at)
        )
    ]
    assert details == [
        {"from": "unknown", "to": "unhealthy"},
        {"from": "unhealthy", "to": "healthy"},
    ]


@pytest.mark.anyio
async def test_a_timeout_counts_as_a_failure(db: Session) -> None:
    environment = _environment(db)
    with respx.mock:
        respx.get(PINNED).mock(side_effect=httpx.ReadTimeout("slow"))
        await _run_check(db, environment)

    (row,) = _rows(db, environment)
    assert row.outcome == HealthCheckOutcome.FAIL
    assert row.http_status is None
    assert environment.consecutive_failures == 1


@pytest.mark.anyio
async def test_a_private_address_is_blocked_and_counts_as_a_failure(db: Session) -> None:
    environment = _environment(db, threshold=1)
    with respx.mock:
        route = respx.get(PINNED).respond(200)
        await _run_check(db, environment, resolver=_private)

    assert not route.called
    (row,) = _rows(db, environment)
    assert row.outcome == HealthCheckOutcome.BLOCKED
    assert environment.consecutive_failures == 1
    assert environment.health_status == HealthStatus.UNHEALTHY


@pytest.mark.anyio
async def test_nothing_is_recorded_when_the_url_changed_during_the_check(db: Session) -> None:
    environment = _environment(db)

    def change_url(request: httpx.Request) -> httpx.Response:
        environment.health_url = "https://other.example.com/ready"
        db.flush()
        return httpx.Response(503)

    with respx.mock:
        respx.get(PINNED).mock(side_effect=change_url)
        await _run_check(db, environment)

    assert _rows(db, environment) == []
    assert environment.consecutive_failures == 0
    assert environment.health_status == HealthStatus.UNKNOWN


@pytest.mark.anyio
async def test_an_environment_whose_url_was_removed_makes_no_request(db: Session) -> None:
    environment = _environment(db, url=None)
    with respx.mock:  # an unmatched request would fail the test
        await _run_check(db, environment)

    assert _rows(db, environment) == []


@pytest.mark.anyio
async def test_a_job_for_another_workspace_checks_nothing(db: Session) -> None:
    environment = _environment(db)
    foreign = make_workspace(db)
    spec = scheduled_check_spec(allow_private=False, resolver=_public)
    job = ClaimedJob(
        id=uuid.uuid4(),
        kind=JobKind.HEALTH_CHECK,
        workspace_id=foreign.id,
        payload=HealthCheckPayload(environment_id=environment.id).model_dump(mode="json"),
        attempt=1,
        max_attempts=1,
    )
    with respx.mock:
        await spec.handler(JobContext(job=job, session=lambda: nullcontext(db), now=NOW))

    assert _rows(db, environment) == []


# --- the table -----------------------------------------------------------------------------


def _row(db: Session, environment: Environment, kind: HealthCheckKind) -> HealthCheck:
    return health_check_repository.add(
        db,
        environment.workspace_id,
        HealthCheck(
            workspace_id=environment.workspace_id,
            environment_id=environment.id,
            kind=kind.value,
            outcome=HealthCheckOutcome.PASS.value,
            checked_at=NOW,
            http_status=200,
            response_time_ms=12,
        ),
    )


def _row_at(
    db: Session, environment: Environment, kind: HealthCheckKind, age: timedelta
) -> uuid.UUID:
    row = HealthCheck(
        workspace_id=environment.workspace_id,
        environment_id=environment.id,
        kind=kind.value,
        outcome=HealthCheckOutcome.PASS.value,
        checked_at=NOW - age,
        http_status=200,
        response_time_ms=12,
    )
    health_check_repository.add(db, environment.workspace_id, row)
    return row.id


def _exists(db: Session, row_id: uuid.UUID) -> bool:
    return db.get(HealthCheck, row_id, populate_existing=True) is not None


def test_retention_deletes_old_scheduled_checks_only(db: Session) -> None:
    environment = _environment(db)
    old = _row_at(db, environment, HealthCheckKind.SCHEDULED, timedelta(days=15))
    recent = _row_at(db, environment, HealthCheckKind.SCHEDULED, timedelta(days=13))
    old_verification = _row_at(db, environment, HealthCheckKind.VERIFICATION, timedelta(days=30))

    retention(db, NOW)

    assert not _exists(db, old)
    assert _exists(db, recent)
    assert _exists(db, old_verification)


def test_retention_still_purges_old_done_jobs_and_keeps_dead_ones(db: Session) -> None:
    environment = _environment(db)
    ids = {}
    for name in ("old_done", "new_done", "old_dead"):
        ids[name] = enqueue(
            db,
            environment.workspace_id,
            JobKind.HEALTH_CHECK,
            HealthCheckPayload(environment_id=environment.id),
            dedupe_key=f"retention:{name}",
        )
    for name, status, age in (
        ("old_done", "done", timedelta(days=8)),
        ("new_done", "done", timedelta(days=1)),
        ("old_dead", "dead", timedelta(days=30)),
    ):
        db.execute(
            text("UPDATE jobs SET status = :s, updated_at = :at WHERE id = :i"),
            {"s": status, "i": ids[name], "at": NOW - age},
        )

    retention(db, NOW)

    db.expire_all()
    assert db.get(Job, ids["old_done"]) is None
    assert db.get(Job, ids["new_done"]) is not None
    assert db.get(Job, ids["old_dead"]) is not None


def test_retention_never_touches_deployments_events_or_audit(db: Session) -> None:
    environment = _environment(db)
    application = db.get(Application, environment.application_id)
    assert application is not None
    release = make_release(db, application)
    make_deployment(db, release, environment, status=DeploymentStatus.SUCCEEDED)
    _row_at(db, environment, HealthCheckKind.SCHEDULED, timedelta(days=40))
    _row_at(db, environment, HealthCheckKind.VERIFICATION, timedelta(days=40))
    before = table_counts(db)
    before.pop("jobs")

    retention(db, NOW + timedelta(days=365))

    after = table_counts(db)
    after.pop("jobs")
    assert after == before
    assert before["deployments"] == 1


def test_health_checks_refuse_update(db: Session) -> None:
    row = _row(db, _environment(db), HealthCheckKind.SCHEDULED)

    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("UPDATE health_checks SET outcome = 'fail' WHERE id = :id"), {"id": row.id})


def test_health_checks_refuse_truncate(db: Session) -> None:
    _row(db, _environment(db), HealthCheckKind.SCHEDULED)

    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("TRUNCATE health_checks"))


def test_verification_rows_are_never_deleted(db: Session) -> None:
    row = _row(db, _environment(db), HealthCheckKind.VERIFICATION)

    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("DELETE FROM health_checks WHERE id = :id"), {"id": row.id})


def test_scheduled_rows_can_be_deleted_for_retention(db: Session) -> None:
    row = _row(db, _environment(db), HealthCheckKind.SCHEDULED)

    db.execute(text("DELETE FROM health_checks WHERE id = :id"), {"id": row.id})

    assert db.get(HealthCheck, row.id, populate_existing=True) is None


def test_test_rows_can_be_deleted_but_never_updated(db: Session) -> None:
    row = _row(db, _environment(db), HealthCheckKind.TEST)
    with pytest.raises(DBAPIError, match="append-only"), db.begin_nested():
        db.execute(text("UPDATE health_checks SET outcome = 'fail' WHERE id = :id"), {"id": row.id})

    db.execute(text("DELETE FROM health_checks WHERE id = :id"), {"id": row.id})

    assert db.get(HealthCheck, row.id, populate_existing=True) is None


def test_retention_keeps_test_rows(db: Session) -> None:
    environment = _environment(db)
    row_id = _row_at(db, environment, HealthCheckKind.TEST, timedelta(days=40))

    retention(db, NOW)

    assert _exists(db, row_id)


@pytest.mark.parametrize(
    ("kind", "outcome", "status"),
    [("probe", "pass", 200), ("scheduled", "maybe", 200), ("scheduled", "pass", 99)],
)
def test_health_checks_refuse_bad_values(db: Session, kind: str, outcome: str, status: int) -> None:
    environment = _environment(db)

    with pytest.raises(IntegrityError), db.begin_nested():
        db.add(
            HealthCheck(
                workspace_id=environment.workspace_id,
                environment_id=environment.id,
                kind=kind,
                outcome=outcome,
                http_status=status,
            )
        )


def test_a_row_cannot_point_at_an_environment_of_another_workspace(db: Session) -> None:
    environment = _environment(db)
    other = make_workspace(db)

    with pytest.raises(IntegrityError), db.begin_nested():
        db.add(
            HealthCheck(
                workspace_id=other.id,
                environment_id=environment.id,
                kind="scheduled",
                outcome="pass",
            )
        )


def test_repository_refuses_a_row_of_another_workspace(db: Session) -> None:
    environment = _environment(db)

    with pytest.raises(ValueError, match="workspace"):
        health_check_repository.add(
            db,
            make_workspace(db).id,
            HealthCheck(
                workspace_id=environment.workspace_id,
                environment_id=environment.id,
                kind="scheduled",
                outcome="pass",
            ),
        )
