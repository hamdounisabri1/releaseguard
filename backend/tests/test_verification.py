"""Verification of a Verifying deployment from health checks (SCRUM-69): ``deployment.verify``
jobs, one check each. Real Postgres, respx for the request, a fake resolver (no DNS) and a frozen
clock that the tests move on by hand.
"""

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import httpx
import respx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ssrf import Resolver
from app.models import AuditLog, Deployment, DeploymentEvent, Environment, HealthCheck, Job
from app.models.enums import DeploymentStatus, HealthCheckKind
from app.schemas.jobs import JobKind, VerifyDeploymentPayload
from app.services import deployment_service
from app.worker.handlers.deployments import verify_spec
from app.worker.runner import ClaimedJob, JobContext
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
PINNED = f"https://{PUBLIC}/ready"
STEP = timedelta(seconds=10)


def _public(host: str, port: int) -> list[str]:
    return [PUBLIC]


def _private(host: str, port: int) -> list[str]:
    return ["10.0.0.5"]


def _verifying(db: Session, *, url: str | None = URL) -> Deployment:
    workspace = make_workspace(db)
    application = make_application(db, workspace)
    environment = make_environment(db, application)
    environment.health_url = url
    release = make_release(db, application)
    deployment = make_deployment(db, release, environment, DeploymentStatus.VERIFYING)
    db.flush()
    return deployment


def _job(deployment: Deployment, payload: VerifyDeploymentPayload | None = None) -> ClaimedJob:
    payload = payload or VerifyDeploymentPayload(deployment_id=deployment.id)
    return ClaimedJob(
        id=uuid.uuid4(),
        kind=JobKind.VERIFY_DEPLOYMENT,
        workspace_id=deployment.workspace_id,
        payload=payload.model_dump(mode="json"),
        attempt=1,
        max_attempts=5,
    )


async def _check(
    db: Session,
    deployment: Deployment,
    *,
    now: datetime = NOW,
    payload: VerifyDeploymentPayload | None = None,
    resolver: Resolver = _public,
) -> None:
    spec = verify_spec(allow_private=False, resolver=resolver)
    await spec.handler(
        JobContext(job=_job(deployment, payload), session=lambda: nullcontext(db), now=now)
    )


async def _run_checks(
    db: Session, deployment: Deployment, count: int, *, resolver: Resolver = _public
) -> None:
    """``count`` consecutive checks, ten seconds apart, the way the follow-up jobs chain."""
    deadline = NOW + timedelta(seconds=300)
    for sequence in range(count):
        db.refresh(deployment)
        if deployment.status != DeploymentStatus.VERIFYING.value:
            return
        await _check(
            db,
            deployment,
            now=NOW + STEP * sequence,
            payload=VerifyDeploymentPayload(
                deployment_id=deployment.id, deadline=deadline, sequence=sequence
            ),
            resolver=resolver,
        )


def _rows(db: Session, deployment: Deployment) -> list[HealthCheck]:
    return list(
        db.scalars(
            select(HealthCheck)
            .where(HealthCheck.deployment_id == deployment.id)
            .order_by(HealthCheck.checked_at)
        )
    )


def _environment(db: Session, deployment: Deployment) -> Environment:
    environment = db.get(Environment, deployment.environment_id)
    assert environment is not None
    db.refresh(environment)
    return environment


def _status(db: Session, deployment: Deployment) -> str:
    db.refresh(deployment)
    return deployment.status


def _event_details(db: Session, deployment: Deployment) -> dict[str, object]:
    event = db.scalars(
        select(DeploymentEvent)
        .where(DeploymentEvent.deployment_id == deployment.id)
        .order_by(DeploymentEvent.created_at.desc())
    ).first()
    assert event is not None
    return dict(event.details)


def _audit_actions(db: Session, deployment: Deployment) -> list[str]:
    return list(db.scalars(select(AuditLog.action).where(AuditLog.target_id == deployment.id)))


async def test_three_passes_succeed_and_the_checks_are_linked_to_the_deployment(
    db: Session,
) -> None:
    deployment = _verifying(db)

    with respx.mock:
        respx.get(PINNED).respond(200)
        await _run_checks(db, deployment, 3)

    assert _status(db, deployment) == "succeeded"
    rows = _rows(db, deployment)
    assert [(r.kind, r.outcome, r.http_status) for r in rows] == [
        (HealthCheckKind.VERIFICATION.value, "pass", 200)
    ] * 3
    assert all(r.environment_id == deployment.environment_id for r in rows)
    environment = _environment(db, deployment)
    assert (environment.health_status, environment.consecutive_failures) == ("healthy", 0)
    assert _event_details(db, deployment) == {"verification": "passed", "checks": 3}
    assert "deployment.finished" in _audit_actions(db, deployment)


async def test_a_503_endpoint_ends_unhealthy_after_the_failure_threshold(db: Session) -> None:
    deployment = _verifying(db)

    with respx.mock:
        route = respx.get(PINNED).respond(503)
        await _run_checks(db, deployment, 10)

    assert route.call_count == 3
    assert _status(db, deployment) == "unhealthy"
    assert len(_rows(db, deployment)) == 3
    assert _environment(db, deployment).health_status == "unhealthy"
    assert _event_details(db, deployment) == {"reason": "failure_threshold", "checks": 3}
    audit = db.scalars(
        select(AuditLog).where(
            AuditLog.target_id == deployment.environment_id,
            AuditLog.action == "environment.health_changed",
        )
    ).one()
    assert audit.details_json == {"from": "unknown", "to": "unhealthy"}


async def test_a_failure_in_a_streak_of_passes_needs_a_fresh_streak(db: Session) -> None:
    deployment = _verifying(db)

    with respx.mock:
        route = respx.get(PINNED)
        route.side_effect = [
            httpx.Response(200),
            httpx.Response(200),
            httpx.Response(503),
            httpx.Response(200),
            httpx.Response(200),
        ]
        await _run_checks(db, deployment, 4)
        assert _status(db, deployment) == "verifying"
        await _run_checks_from(db, deployment, start=4, count=1)

    assert _status(db, deployment) == "verifying"
    assert len(_rows(db, deployment)) == 5


async def _run_checks_from(db: Session, deployment: Deployment, *, start: int, count: int) -> None:
    deadline = NOW + timedelta(seconds=300)
    for sequence in range(start, start + count):
        await _check(
            db,
            deployment,
            now=NOW + STEP * sequence,
            payload=VerifyDeploymentPayload(
                deployment_id=deployment.id, deadline=deadline, sequence=sequence
            ),
        )


async def test_reaching_the_deadline_without_enough_passes_ends_unhealthy(db: Session) -> None:
    deployment = _verifying(db)
    deadline = NOW + timedelta(seconds=60)

    with respx.mock:
        route = respx.get(PINNED)
        route.side_effect = [httpx.Response(200), httpx.Response(503)]
        await _check(
            db,
            deployment,
            now=NOW,
            payload=VerifyDeploymentPayload(deployment_id=deployment.id, deadline=deadline),
        )
        assert _status(db, deployment) == "verifying"
        await _check(
            db,
            deployment,
            now=deadline,
            payload=VerifyDeploymentPayload(
                deployment_id=deployment.id, deadline=deadline, sequence=1
            ),
        )

    assert _status(db, deployment) == "unhealthy"
    assert _event_details(db, deployment) == {"reason": "verify_timeout", "checks": 2}
    assert _environment(db, deployment).health_status == "unhealthy"


async def test_the_first_job_sets_the_deadline_from_the_environment(db: Session) -> None:
    deployment = _verifying(db)
    environment = _environment(db, deployment)
    environment.verify_timeout_seconds = 30
    db.flush()

    with respx.mock:
        respx.get(PINNED).respond(503)
        await _check(db, deployment)

    job = db.scalars(
        select(Job).where(Job.dedupe_key == f"deployment.verify:{deployment.id}:1")
    ).one()
    assert VerifyDeploymentPayload.model_validate(job.payload) == VerifyDeploymentPayload(
        deployment_id=deployment.id, deadline=NOW + timedelta(seconds=30), sequence=1
    )


def _entered_verifying(db: Session, deployment: Deployment, at: datetime) -> None:
    db.add(
        DeploymentEvent(
            workspace_id=deployment.workspace_id,
            deployment_id=deployment.id,
            from_status=DeploymentStatus.DEPLOYING.value,
            to_status=DeploymentStatus.VERIFYING.value,
            source="worker",
            created_at=at,
        )
    )
    db.flush()


async def test_the_deadline_counts_from_when_the_deployment_entered_verifying(
    db: Session,
) -> None:
    deployment = _verifying(db)
    _entered_verifying(db, deployment, NOW - timedelta(seconds=100))  # 300 s window

    with respx.mock:
        respx.get(PINNED).respond(503)
        await _check(db, deployment)

    job = db.scalars(
        select(Job).where(Job.dedupe_key == f"deployment.verify:{deployment.id}:1")
    ).one()
    assert VerifyDeploymentPayload.model_validate(job.payload).deadline == NOW + timedelta(
        seconds=200
    )


async def test_a_first_job_that_runs_after_the_window_ends_unhealthy_after_one_check(
    db: Session,
) -> None:
    deployment = _verifying(db)
    _entered_verifying(db, deployment, NOW - timedelta(seconds=400))  # window ended 100 s ago

    with respx.mock:
        route = respx.get(PINNED).respond(503)
        await _check(db, deployment)

    assert route.call_count == 1
    assert _status(db, deployment) == "unhealthy"
    assert len(_rows(db, deployment)) == 1
    assert _event_details(db, deployment) == {"reason": "verify_timeout", "checks": 1}


async def test_a_late_first_job_still_succeeds_when_its_check_completes_the_passes(
    db: Session,
) -> None:
    deployment = _verifying(db)
    _environment(db, deployment).verify_successes = 1
    _entered_verifying(db, deployment, NOW - timedelta(seconds=400))

    with respx.mock:
        respx.get(PINNED).respond(200)
        await _check(db, deployment)

    assert _status(db, deployment) == "succeeded"


async def test_a_url_changed_during_the_request_records_nothing_and_queues_the_next_check(
    db: Session,
) -> None:
    deployment = _verifying(db)
    environment = _environment(db, deployment)
    deadline = NOW + timedelta(seconds=300)
    payload = VerifyDeploymentPayload(deployment_id=deployment.id, deadline=deadline, sequence=2)
    before = table_counts(db)

    def change_url(request: httpx.Request) -> httpx.Response:
        environment.health_url = "https://other.example.com/ready"
        db.flush()
        return httpx.Response(200)

    with respx.mock:
        respx.get(PINNED).mock(side_effect=change_url)
        await _check(db, deployment, payload=payload)

    assert _status(db, deployment) == "verifying"
    assert _rows(db, deployment) == []
    after = table_counts(db)
    assert after == {**before, "jobs": before["jobs"] + 1}
    job = db.scalars(
        select(Job).where(Job.dedupe_key == f"deployment.verify:{deployment.id}:3")
    ).one()
    assert VerifyDeploymentPayload.model_validate(job.payload) == VerifyDeploymentPayload(
        deployment_id=deployment.id, deadline=deadline, sequence=3
    )
    assert job.run_after == NOW + timedelta(seconds=10)
    assert _environment(db, deployment).health_status == "unknown"


async def test_clearing_the_health_url_during_verification_ends_unhealthy(db: Session) -> None:
    deployment = _verifying(db)
    deadline = NOW + timedelta(seconds=300)

    with respx.mock:
        route = respx.get(PINNED).respond(503)
        await _check(
            db,
            deployment,
            payload=VerifyDeploymentPayload(deployment_id=deployment.id, deadline=deadline),
        )
        _environment(db, deployment).health_url = None
        db.flush()
        await _check(
            db,
            deployment,
            now=NOW + STEP,
            payload=VerifyDeploymentPayload(
                deployment_id=deployment.id, deadline=deadline, sequence=1
            ),
        )

    assert route.call_count == 1
    assert _status(db, deployment) == "unhealthy"
    assert _event_details(db, deployment) == {"reason": "health_url_removed"}
    assert _environment(db, deployment).health_status == "unhealthy"
    assert len(_rows(db, deployment)) == 1


async def test_a_later_job_with_a_cleared_url_does_not_pass_even_without_checks(
    db: Session,
) -> None:
    deployment = _verifying(db, url=None)

    with respx.mock:
        await _check(
            db,
            deployment,
            payload=VerifyDeploymentPayload(
                deployment_id=deployment.id, deadline=NOW + timedelta(seconds=300), sequence=1
            ),
        )

    assert _status(db, deployment) == "unhealthy"
    assert _event_details(db, deployment) == {"reason": "health_url_removed"}


async def test_unhealthy_keeps_the_failure_count_for_the_scheduled_checks(db: Session) -> None:
    deployment = _verifying(db)

    with respx.mock:
        respx.get(PINNED).respond(503)
        await _run_checks(db, deployment, 10)

    assert _status(db, deployment) == "unhealthy"
    environment = _environment(db, deployment)
    assert (environment.health_status, environment.consecutive_failures) == ("unhealthy", 3)


async def test_no_health_url_succeeds_at_once_and_says_so(db: Session) -> None:
    deployment = _verifying(db, url=None)

    with respx.mock:
        await _check(db, deployment)

    assert _status(db, deployment) == "succeeded"
    assert _rows(db, deployment) == []
    assert _event_details(db, deployment) == {"verification": "no_health_url"}


async def test_a_deployment_no_longer_verifying_records_nothing(db: Session) -> None:
    deployment = _verifying(db)
    deployment_service.finish_verification(
        db, deployment, healthy=False, details={"reason": "x"}, now=NOW
    )
    before = table_counts(db)

    with respx.mock:
        route = respx.get(PINNED).respond(200)
        await _check(db, deployment)

    assert route.call_count == 0
    assert _rows(db, deployment) == []
    assert table_counts(db) == before


async def test_a_blocked_url_counts_as_a_failure_and_sends_no_request(db: Session) -> None:
    deployment = _verifying(db)

    with respx.mock(assert_all_called=False) as router:
        route = router.get(PINNED).respond(200)
        await _run_checks(db, deployment, 5, resolver=_private)

    assert route.call_count == 0
    assert _status(db, deployment) == "unhealthy"
    rows = _rows(db, deployment)
    assert [r.outcome for r in rows] == ["blocked"] * 3
    assert all(r.error_message == "address_not_allowed" for r in rows)


async def test_a_follow_up_job_is_queued_with_the_next_sequence_and_is_deduped(
    db: Session,
) -> None:
    deployment = _verifying(db)
    deadline = NOW + timedelta(seconds=300)
    payload = VerifyDeploymentPayload(deployment_id=deployment.id, deadline=deadline, sequence=4)

    with respx.mock:
        respx.get(PINNED).respond(200)
        await _check(db, deployment, payload=payload)
        # The same job running again (an overlapping retry) can't queue a second follow-up.
        await _check(db, deployment, payload=payload)

    jobs = list(
        db.scalars(select(Job).where(Job.dedupe_key == f"deployment.verify:{deployment.id}:5"))
    )
    assert len(jobs) == 1
    assert VerifyDeploymentPayload.model_validate(jobs[0].payload) == VerifyDeploymentPayload(
        deployment_id=deployment.id, deadline=deadline, sequence=5
    )
    assert jobs[0].run_after == NOW + timedelta(seconds=10)


async def test_a_dead_verify_job_ends_unhealthy_with_verification_error(db: Session) -> None:
    deployment = _verifying(db)
    spec = verify_spec(allow_private=False)
    assert spec.on_dead is not None

    spec.on_dead(db, _job(deployment))

    assert _status(db, deployment) == "unhealthy"
    assert _event_details(db, deployment) == {"reason": "verification_error"}
    # A second death (or one after the deployment moved on) changes nothing.
    before = table_counts(db)
    spec.on_dead(db, _job(deployment))
    assert table_counts(db) == before
