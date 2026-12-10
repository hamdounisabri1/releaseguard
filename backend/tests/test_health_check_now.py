"""``POST /environments/{id}/health/check-now`` (SCRUM-72): an Admin queues one ``health.check``
job; the worker's run of it writes a ``health_checks`` row. The API never calls the health URL.
"""

import httpx
import pytest
import respx
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import Application, AuditLog, Environment, Job
from app.models.enums import ApplicationStatus, JobStatus
from app.schemas.jobs import HealthCheckPayload, JobKind
from app.services.jobs import enqueue
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import (
    make_application,
    make_environment,
    make_workspace,
    make_workspace_user,
)
from tests.snapshots import table_counts
from tests.test_health_checks import NOW, PINNED, URL, _public, _rows, _run_check

ORIGIN = {"Origin": SITE_ORIGIN}
ACTION = "environment.health_check_requested"


def _url(environment: Environment) -> str:
    return f"/api/v1/environments/{environment.id}/health/check-now"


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


async def test_admin_queues_one_check_and_running_it_writes_history(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db)

    response = await db_client.post(_url(environment), headers=ORIGIN)

    assert (response.status_code, response.json()) == (202, {"queued": True})
    (job,) = _jobs(db, environment)
    assert job.max_attempts == 1
    assert _audits(db) == 1
    with respx.mock:
        respx.get(PINNED).mock(return_value=httpx.Response(200))
        await _run_check(db, environment, now=NOW, resolver=_public)
    assert len(_rows(db, environment)) == 1


async def test_second_call_while_one_is_pending_queues_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db)
    await db_client.post(_url(environment), headers=ORIGIN)
    before = table_counts(db)

    response = await db_client.post(_url(environment), headers=ORIGIN)

    assert response.json() == {"queued": False}
    assert table_counts(db) == before
    assert len(_jobs(db, environment)) == 1


@pytest.mark.parametrize("status", [JobStatus.PENDING, JobStatus.RUNNING])
async def test_an_open_scheduled_check_queues_nothing(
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

    assert response.status_code == 202
    assert response.json() == {"queued": False}
    assert table_counts(db) == before


@pytest.mark.parametrize("role", [Role.DEVELOPER, Role.REVIEWER, Role.VIEWER])
async def test_only_an_admin_may_check_now(db_client: AsyncClient, db: Session, role: Role) -> None:
    environment = _setup(db_client, db, role)
    before = table_counts(db)

    response = await db_client.post(_url(environment), headers=ORIGIN)

    assert response.status_code == 403
    assert table_counts(db) == before


async def test_another_workspaces_environment_is_404(db_client: AsyncClient, db: Session) -> None:
    other = _setup(db_client, db)
    mine = make_workspace(db)
    sign_in(db_client, db, make_workspace_user(db, mine, Role.ADMIN).id, mine.id)
    before = table_counts(db)

    response = await db_client.post(_url(other), headers=ORIGIN)

    assert response.status_code == 404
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
