"""``POST/GET /environments/{id}/health/test`` (SCRUM-126): an Admin queues one test request to
the environment's health URL; the worker stores a ``test`` row and never changes the
environment's health. The API never calls the URL.
"""

import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta

import httpx
import pytest
import respx
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.core.ssrf import Resolver
from app.models import Application, AuditLog, Environment, HealthCheck, Job
from app.models.enums import (
    ApplicationStatus,
    EnvironmentType,
    HealthCheckKind,
    HealthCheckOutcome,
    HealthStatus,
    JobStatus,
)
from app.schemas.jobs import HealthCheckPayload, JobKind
from app.services.jobs import enqueue
from app.worker.handlers.health import scheduled_check_spec
from app.worker.runner import ClaimedJob, JobContext
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import (
    make_application,
    make_environment,
    make_workspace,
    make_workspace_user,
)
from tests.snapshots import table_counts
from tests.test_health_checks import NOW, PINNED, URL, _private, _public, _rows

ORIGIN = {"Origin": SITE_ORIGIN}
ACTION = "environment.health_test_requested"


def _url(environment: Environment) -> str:
    return f"/api/v1/environments/{environment.id}/health/test"


def _setup(
    db_client: AsyncClient, db: Session, role: Role = Role.ADMIN, *, url: str | None = URL
) -> Environment:
    workspace = make_workspace(db)
    environment = make_environment(db, make_application(db, workspace))
    environment.health_url = url
    db.flush()
    sign_in(db_client, db, make_workspace_user(db, workspace, role).id, workspace.id)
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


def _audits(db: Session) -> int:
    return (
        db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == ACTION)) or 0
    )


async def _run(
    db: Session,
    environment: Environment,
    *,
    test: bool = True,
    resolver: Resolver = _public,
    now: datetime = NOW,
) -> None:
    spec = scheduled_check_spec(allow_private=False, resolver=resolver)
    job = ClaimedJob(
        id=uuid.uuid4(),
        kind=JobKind.HEALTH_CHECK,
        workspace_id=environment.workspace_id,
        payload=HealthCheckPayload(environment_id=environment.id, test=test).model_dump(
            mode="json"
        ),
        attempt=1,
        max_attempts=1,
    )
    await spec.handler(JobContext(job=job, session=lambda: nullcontext(db), now=now))


async def _queue_and_run(
    db_client: AsyncClient, db: Session, environment: Environment, resolver: Resolver = _public
) -> None:
    response = await db_client.post(_url(environment), headers=ORIGIN)
    assert response.status_code == 202
    assert response.json()["queued"] is True
    await _run(db, environment, resolver=resolver)


async def test_admin_queues_a_test_and_running_it_stores_a_test_row_only(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db)

    response = await db_client.post(_url(environment), headers=ORIGIN)

    body = response.json()
    assert (response.status_code, body["queued"]) == (202, True)
    assert body["requested_at"]
    (job,) = _jobs(db, environment)
    assert job.max_attempts == 1
    assert job.payload["test"] is True
    assert _audits(db) == 1
    with respx.mock:
        respx.get(PINNED).mock(return_value=httpx.Response(200))
        await _run(db, environment)
    (row,) = _rows(db, environment)
    assert (row.kind, row.outcome, row.http_status) == (HealthCheckKind.TEST, "pass", 200)
    assert row.deployment_id is None
    assert row.checked_at == NOW


async def test_a_failed_test_leaves_the_health_state_untouched(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db)
    environment.failure_threshold = 1
    db.flush()
    audits_before = db.scalar(select(func.count()).select_from(AuditLog))
    with respx.mock:
        respx.get(PINNED).mock(return_value=httpx.Response(503))
        await _queue_and_run(db_client, db, environment)

    (row,) = _rows(db, environment)
    assert row.outcome == HealthCheckOutcome.FAIL
    assert environment.health_status == HealthStatus.UNKNOWN
    assert environment.consecutive_failures == 0
    assert environment.last_checked_at is None
    # Only the request's own audit entry: no health_changed.
    assert db.scalar(select(func.count()).select_from(AuditLog)) == (audits_before or 0) + 1


async def test_a_private_address_is_blocked_with_its_reason(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db)
    with respx.mock:
        route = respx.get(PINNED).respond(200)
        await _queue_and_run(db_client, db, environment, resolver=_private)

    assert not route.called
    response = await db_client.get(_url(environment))
    body = response.json()
    assert (body["outcome"], body["error"], body["http_status"]) == (
        "blocked",
        "address_not_allowed",
        None,
    )
    assert environment.health_status == HealthStatus.UNKNOWN


async def test_a_timeout_is_stored_as_a_failure_with_its_reason(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db)
    with respx.mock:
        respx.get(PINNED).mock(side_effect=httpx.ReadTimeout("slow"))
        await _queue_and_run(db_client, db, environment)

    body = (await db_client.get(_url(environment))).json()
    assert (body["outcome"], body["error"], body["http_status"]) == ("fail", "timeout", None)


async def test_a_redirect_is_refused_and_stored_with_its_reason(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db)
    with respx.mock:
        respx.get(PINNED).mock(
            return_value=httpx.Response(302, headers={"Location": "http://169.254.169.254/"})
        )
        await _queue_and_run(db_client, db, environment)

    body = (await db_client.get(_url(environment))).json()
    assert (body["outcome"], body["error"], body["http_status"]) == (
        "fail",
        "redirect_refused",
        302,
    )


async def test_get_returns_null_before_any_test_and_the_newest_test_only(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db)
    assert (await db_client.get(_url(environment))).json() is None
    # A scheduled row never shows up as the last test.
    with respx.mock:
        respx.get(PINNED).mock(return_value=httpx.Response(200))
        await _run(db, environment, test=False)
    assert (await db_client.get(_url(environment))).json() is None

    with respx.mock:
        respx.get(PINNED).mock(return_value=httpx.Response(503))
        await _run(db, environment, now=NOW - timedelta(hours=1))
    with respx.mock:
        respx.get(PINNED).mock(return_value=httpx.Response(200))
        await _run(db, environment)

    body = (await db_client.get(_url(environment))).json()
    assert (body["outcome"], body["http_status"]) == ("pass", 200)
    assert set(body) == {"outcome", "http_status", "response_time_ms", "error", "checked_at"}


async def test_second_call_while_one_is_pending_queues_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db)
    await db_client.post(_url(environment), headers=ORIGIN)
    before = table_counts(db)

    response = await db_client.post(_url(environment), headers=ORIGIN)

    assert (response.status_code, response.json()["queued"]) == (202, False)
    assert table_counts(db) == before
    assert len(_jobs(db, environment)) == 1


@pytest.mark.parametrize("status", [JobStatus.PENDING, JobStatus.RUNNING])
async def test_an_open_scheduled_check_queues_no_test(
    db_client: AsyncClient, db: Session, status: JobStatus
) -> None:
    environment = _setup(db_client, db)
    job_id = enqueue(
        db,
        environment.workspace_id,
        JobKind.HEALTH_CHECK,
        HealthCheckPayload(environment_id=environment.id),
        dedupe_key=f"{JobKind.HEALTH_CHECK}:{environment.id}:1765000000",
        max_attempts=1,
    )
    job = db.get(Job, job_id)
    assert job is not None
    job.status = status.value
    db.flush()
    before = table_counts(db)

    response = await db_client.post(_url(environment), headers=ORIGIN)

    assert response.json()["queued"] is False
    assert table_counts(db) == before


@pytest.mark.parametrize("role", [Role.DEVELOPER, Role.REVIEWER, Role.VIEWER])
async def test_only_an_admin_may_queue_a_test(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    environment = _setup(db_client, db, role)
    before = table_counts(db)

    response = await db_client.post(_url(environment), headers=ORIGIN)

    assert response.status_code == 403
    assert table_counts(db) == before


async def test_a_viewer_may_read_the_last_test(db_client: AsyncClient, db: Session) -> None:
    environment = _setup(db_client, db, Role.VIEWER)

    response = await db_client.get(_url(environment))

    assert (response.status_code, response.json()) == (200, None)


async def test_another_workspaces_environment_is_404(db_client: AsyncClient, db: Session) -> None:
    other = _setup(db_client, db)
    mine = make_workspace(db)
    sign_in(db_client, db, make_workspace_user(db, mine, Role.ADMIN).id, mine.id)
    before = table_counts(db)

    post = await db_client.post(_url(other), headers=ORIGIN)
    get = await db_client.get(_url(other))

    assert (post.status_code, get.status_code) == (404, 404)
    assert table_counts(db) == before


async def test_environment_without_a_health_url_is_409(db_client: AsyncClient, db: Session) -> None:
    environment = _setup(db_client, db, url=None)
    before = table_counts(db)

    response = await db_client.post(_url(environment), headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "health_url_missing"
    assert table_counts(db) == before


async def test_archived_application_is_409(db_client: AsyncClient, db: Session) -> None:
    environment = _setup(db_client, db)
    application = db.get(Application, environment.application_id)
    assert application is not None
    application.status = ApplicationStatus.ARCHIVED.value
    db.flush()
    before = table_counts(db)

    response = await db_client.post(_url(environment), headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "application_archived"
    assert table_counts(db) == before


async def test_nothing_is_recorded_when_the_url_changed_during_the_test(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db)

    def change_url(request: httpx.Request) -> httpx.Response:
        environment.health_url = "https://other.example.com/ready"
        db.flush()
        return httpx.Response(200)

    with respx.mock:
        respx.get(PINNED).mock(side_effect=change_url)
        await _run(db, environment)

    assert db.scalars(select(HealthCheck)).all() == []


# --- a test belongs to the URL it probed, and only the latest is kept ----------------------


async def _patch(db_client: AsyncClient, environment: Environment, body: dict[str, object]) -> int:
    response = await db_client.patch(
        f"/api/v1/environments/{environment.id}", json=body, headers=ORIGIN
    )
    return response.status_code


async def _checklist_status(db_client: AsyncClient, environment: Environment) -> str:
    response = await db_client.get(f"/api/v1/applications/{environment.application_id}/connection")
    (item,) = [
        i
        for i in response.json()["items"]
        if i["key"] == "health_url" and i["environment_id"] == str(environment.id)
    ]
    return str(item["status"])


async def _passed_test(db_client: AsyncClient, db: Session, environment: Environment) -> None:
    with respx.mock:
        respx.get(PINNED).mock(return_value=httpx.Response(200))
        await _run(db, environment)
    assert (await db_client.get(_url(environment))).json()["outcome"] == "pass"
    assert await _checklist_status(db_client, environment) == "done"


@pytest.mark.parametrize("new_url", ["https://other.example.com/ready", None])
async def test_changing_or_clearing_the_health_url_drops_the_old_test(
    db_client: AsyncClient, db: Session, new_url: str | None
) -> None:
    environment = _setup(db_client, db)
    await _passed_test(db_client, db, environment)

    assert await _patch(db_client, environment, {"health_url": new_url}) == 200

    assert (await db_client.get(_url(environment))).json() is None
    assert await _checklist_status(db_client, environment) == "pending"
    assert _rows(db, environment) == []


async def test_changing_other_fields_or_resending_the_url_keeps_the_test(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db)
    await _passed_test(db_client, db, environment)

    assert await _patch(db_client, environment, {"timeout_ms": 2500}) == 200
    assert await _patch(db_client, environment, {"health_url": URL}) == 200

    assert (await db_client.get(_url(environment))).json()["outcome"] == "pass"
    assert await _checklist_status(db_client, environment) == "done"
    assert len(_rows(db, environment)) == 1


async def test_changing_a_url_keeps_the_tests_of_other_environments(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db)
    application = db.get(Application, environment.application_id)
    assert application is not None
    other = make_environment(db, application, EnvironmentType.STAGING)
    other.health_url = URL
    db.flush()
    await _passed_test(db_client, db, environment)
    with respx.mock:
        respx.get(PINNED).mock(return_value=httpx.Response(200))
        await _run(db, other)

    assert (
        await _patch(db_client, environment, {"health_url": "https://other.example.com/x"}) == 200
    )

    assert _rows(db, environment) == []
    assert len(_rows(db, other)) == 1


async def test_two_tests_leave_one_row(db_client: AsyncClient, db: Session) -> None:
    environment = _setup(db_client, db)
    with respx.mock:
        respx.get(PINNED).mock(return_value=httpx.Response(200))
        await _run(db, environment)
    with respx.mock:
        respx.get(PINNED).mock(return_value=httpx.Response(503))
        await _run(db, environment, now=NOW + timedelta(minutes=1))

    (row,) = _rows(db, environment)
    assert (row.kind, row.outcome, row.http_status) == (HealthCheckKind.TEST, "fail", 503)
