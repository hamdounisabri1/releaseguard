"""``GET /dashboard/summary`` (SCRUM-99): every number equals the total of the list it links
to, the range edges, the empty workspace, scoping, and dead jobs without their payload.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import Application, Deployment, Environment, Job, Release, Workspace
from app.models.enums import (
    ApplicationStatus,
    DeploymentStatus,
    EnvironmentType,
    HealthStatus,
    JobStatus,
)
from tests.conftest import sign_in
from tests.factories import (
    make_application,
    make_approval_request,
    make_deployment,
    make_environment,
    make_release,
    make_standard_environments,
    make_workspace,
    make_workspace_user,
)

URL = "/api/v1/dashboard/summary"
E = EnvironmentType
S = DeploymentStatus
T0 = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
EMPTY_COUNTS = {
    "applications": 0,
    "succeeded": 0,
    "failed": 0,
    "unhealthy": 0,
    "pending_approvals": 0,
    "unhealthy_environments": 0,
    "dead_jobs": 0,
}


def _sign_in_as(client: AsyncClient, db: Session, workspace: Workspace, role: Role) -> None:
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)


def _setup(
    db: Session, workspace: Workspace, name: str = "TaskFlow"
) -> tuple[Application, dict[EnvironmentType, Environment], Release]:
    application = make_application(db, workspace, name=name)
    environments = make_standard_environments(db, application)
    return application, environments, make_release(db, application, version="1.2.0")


def _deployed(
    db: Session,
    release: Release,
    environment: Environment,
    status: DeploymentStatus,
    at: datetime,
) -> Deployment:
    deployment = make_deployment(db, release, environment, status)
    deployment.created_at = at
    db.flush()
    return deployment


def _job(
    db: Session,
    workspace: Workspace | None,
    status: JobStatus = JobStatus.DEAD,
    *,
    kind: str = "deployment.dispatch",
    updated_at: datetime = T0,
) -> Job:
    job = Job(
        workspace_id=workspace.id if workspace else None,
        kind=kind,
        payload={"marker": "payload-must-not-leak"},
        status=status.value,
        attempts=5,
        last_error="ConnectError",
        updated_at=updated_at,
    )
    db.add(job)
    db.flush()
    return job


async def _summary(client: AsyncClient, **params: str) -> dict[str, Any]:
    response = await client.get(URL, params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def _total(client: AsyncClient, url: str, **params: str) -> int:
    response = await client.get(url, params=params)
    assert response.status_code == 200, response.text
    total: int = response.json()["total"]
    return total


async def test_counts_equal_the_totals_of_the_lists_they_link_to(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    _sign_in_as(db_client, db, workspace, Role.VIEWER)
    _, environments, release = _setup(db, workspace)
    now = datetime.now(UTC)
    development = environments[E.DEVELOPMENT]
    for status, count in ((S.SUCCEEDED, 3), (S.FAILED, 2), (S.UNHEALTHY, 1)):
        for hours in range(count):
            _deployed(db, release, development, status, now - timedelta(hours=hours + 1))
    old = _deployed(db, release, development, S.SUCCEEDED, now - timedelta(days=60))

    # One request can be decided; an expired, a stale and an archived one can't.
    production = environments[E.PRODUCTION]
    waiting = make_approval_request(db, release, production)
    make_approval_request(db, release, production, expires_at=now - timedelta(minutes=1))
    make_approval_request(db, release, production, base_deployment_id=old.id)
    archived, archived_environments, archived_release = _setup(db, workspace, "Old app")
    make_approval_request(db, archived_release, archived_environments[E.PRODUCTION])
    archived.status = ApplicationStatus.ARCHIVED.value
    db.flush()

    body = await _summary(db_client)

    counts = body["counts"]
    period = {"from": body["range_from"], "to": body["range_to"]}
    for name in ("succeeded", "failed", "unhealthy"):
        assert counts[name] == await _total(db_client, "/api/v1/deployments", status=name, **period)
    assert (counts["succeeded"], counts["failed"], counts["unhealthy"]) == (3, 2, 1)
    assert counts["pending_approvals"] == await _total(db_client, "/api/v1/approvals") == 1
    assert [item["deployment_id"] for item in body["pending"]] == [str(waiting.id)]
    assert counts["applications"] == await _total(db_client, "/api/v1/applications") == 1
    assert body["success_rate"] == pytest.approx(0.5)


async def test_the_range_includes_from_and_excludes_to(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _sign_in_as(db_client, db, workspace, Role.VIEWER)
    _, environments, release = _setup(db, workspace)
    development = environments[E.DEVELOPMENT]
    start, end = T0, T0 + timedelta(days=1)
    at_start = _deployed(db, release, development, S.FAILED, start)
    _deployed(db, release, development, S.FAILED, start - timedelta(microseconds=1))
    at_end = _deployed(db, release, development, S.UNHEALTHY, end)

    body = await _summary(db_client, **{"from": start.isoformat(), "to": end.isoformat()})

    assert (body["counts"]["failed"], body["counts"]["unhealthy"]) == (1, 0)
    assert [item["id"] for item in body["failures"]] == [str(at_start.id)]
    assert body["success_rate"] == 0
    # Recent activity is not limited to the range.
    assert body["recent"][0]["id"] == str(at_end.id)
    assert len(body["recent"]) == 3


async def test_the_default_range_is_the_last_30_days(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _sign_in_as(db_client, db, workspace, Role.VIEWER)
    _, environments, release = _setup(db, workspace)
    now = datetime.now(UTC)
    development = environments[E.DEVELOPMENT]
    _deployed(db, release, development, S.SUCCEEDED, now - timedelta(days=29))
    _deployed(db, release, development, S.SUCCEEDED, now - timedelta(days=31))

    body = await _summary(db_client)

    range_from = datetime.fromisoformat(body["range_from"])
    range_to = datetime.fromisoformat(body["range_to"])
    assert range_to - range_from == timedelta(days=30)
    assert abs(range_to - datetime.now(UTC)) < timedelta(minutes=1)
    assert body["counts"]["succeeded"] == 1
    assert body["success_rate"] == 1
    assert len(body["recent"]) == 2


async def test_no_success_rate_without_a_finished_deployment(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    _sign_in_as(db_client, db, workspace, Role.VIEWER)
    _, environments, release = _setup(db, workspace)
    _deployed(db, release, environments[E.DEVELOPMENT], S.CANCELLED, datetime.now(UTC))

    body = await _summary(db_client)

    assert body["success_rate"] is None
    assert body["failures"] == []


async def test_failures_and_recent_are_capped_newest_first(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    _sign_in_as(db_client, db, workspace, Role.VIEWER)
    _, environments, release = _setup(db, workspace)
    development = environments[E.DEVELOPMENT]
    now = datetime.now(UTC)
    deployments = [
        _deployed(
            db,
            release,
            development,
            S.FAILED if age % 2 else S.UNHEALTHY,
            now - timedelta(hours=age),
        )
        for age in range(1, 13)
    ]
    newest_first = [str(deployment.id) for deployment in deployments]

    body = await _summary(db_client)

    assert [item["id"] for item in body["failures"]] == newest_first[:5]
    assert [item["id"] for item in body["recent"]] == newest_first[:10]
    assert (body["counts"]["failed"], body["counts"]["unhealthy"]) == (6, 6)
    assert body["recent"][0]["application_name"] == "TaskFlow"


async def test_the_matrix_lists_active_applications_in_promotion_order(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    _sign_in_as(db_client, db, workspace, Role.VIEWER)
    application = make_application(db, workspace, name="Beta")
    production = make_environment(db, application, E.PRODUCTION)
    make_environment(db, application, E.STAGING)
    development = make_environment(db, application, E.DEVELOPMENT)
    release = make_release(db, application, version="2.0.0")
    live = make_deployment(db, release, development, S.SUCCEEDED)
    development.current_deployment_id = live.id
    production.health_status = HealthStatus.UNHEALTHY.value
    make_application(db, workspace, name="Alpha")  # no environments yet
    archived = make_application(db, workspace, name="Gone")
    make_environment(db, archived, E.PRODUCTION).health_status = HealthStatus.UNHEALTHY.value
    archived.status = ApplicationStatus.ARCHIVED.value
    db.flush()

    body = await _summary(db_client)

    assert [row["application_name"] for row in body["matrix"]] == ["Alpha", "Beta"]
    assert body["matrix"][0]["environments"] == []
    cells = body["matrix"][1]["environments"]
    assert [cell["environment_type"] for cell in cells] == ["development", "staging", "production"]
    assert cells[0]["current_deployment_id"] == str(live.id)
    assert (cells[0]["current_version"], cells[0]["current_status"]) == ("2.0.0", "succeeded")
    assert cells[1]["current_version"] is None
    assert cells[2]["health_status"] == "unhealthy"
    assert body["counts"]["applications"] == 2
    assert body["counts"]["unhealthy_environments"] == 1


async def test_dead_jobs_are_listed_without_their_payload(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    _sign_in_as(db_client, db, workspace, Role.VIEWER)
    older = _job(db, workspace, updated_at=T0 - timedelta(hours=1))
    newer = _job(db, workspace, kind="health.check")
    _job(db, workspace, JobStatus.PENDING)
    _job(db, workspace, JobStatus.DONE)
    _job(db, None)  # a global job belongs to no workspace's dashboard
    for _ in range(9):
        _job(db, workspace, updated_at=T0 - timedelta(days=1))

    response = await db_client.get(URL)

    assert "payload-must-not-leak" not in response.text
    body = response.json()
    assert body["counts"]["dead_jobs"] == 11
    assert len(body["dead_jobs"]) == 10
    assert [job["id"] for job in body["dead_jobs"][:2]] == [str(newer.id), str(older.id)]
    assert set(body["dead_jobs"][0]) == {"id", "kind", "last_error", "attempts", "updated_at"}
    assert body["dead_jobs"][0]["last_error"] == "ConnectError"


async def test_an_empty_workspace_sees_zeros_and_nothing_of_another_workspace(
    db_client: AsyncClient, db: Session
) -> None:
    other = make_workspace(db)
    _, environments, release = _setup(db, other)
    development = environments[E.DEVELOPMENT]
    live = _deployed(db, release, development, S.SUCCEEDED, datetime.now(UTC))
    development.current_deployment_id = live.id
    development.health_status = HealthStatus.UNHEALTHY.value
    _deployed(db, release, development, S.FAILED, datetime.now(UTC))
    _deployed(db, release, development, S.UNHEALTHY, datetime.now(UTC))
    make_approval_request(db, release, environments[E.PRODUCTION])
    _job(db, other)
    _job(db, None)
    workspace = make_workspace(db)
    _sign_in_as(db_client, db, workspace, Role.ADMIN)

    body = await _summary(db_client)

    assert body["counts"] == EMPTY_COUNTS
    assert body["success_rate"] is None
    for name in ("matrix", "recent", "failures", "pending", "dead_jobs"):
        assert body[name] == [], name


@pytest.mark.parametrize("role", list(Role))
async def test_every_role_can_read_the_summary(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    _sign_in_as(db_client, db, make_workspace(db), role)

    assert (await db_client.get(URL)).status_code == 200


async def test_the_summary_needs_a_session(db_client: AsyncClient) -> None:
    assert (await db_client.get(URL)).status_code == 401


@pytest.mark.parametrize(
    "params",
    [
        {"from": "2026-03-02T00:00:00Z", "to": "2026-03-01T00:00:00Z"},
        {"from": "2026-03-02T00:00:00Z", "to": "2026-03-02T00:00:00Z"},
        {"from": "2999-01-01T00:00:00Z"},  # after the default `to`
        {"to": "0001-01-02T00:00:00Z"},  # the default `from` would be before year 1
        {"from": "yesterday"},
        {"from": "2026-03-01T00:00:00"},  # no time zone
    ],
)
async def test_a_bad_or_reversed_range_is_422(
    db_client: AsyncClient, db: Session, params: dict[str, str]
) -> None:
    _sign_in_as(db_client, db, make_workspace(db), Role.VIEWER)

    assert (await db_client.get(URL, params=params)).status_code == 422
