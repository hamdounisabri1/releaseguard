"""``GET /environments/{id}/health-checks`` (SCRUM-74): the check history, newest first, without
``test`` rows unless asked for.
"""

import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import Application, Environment, HealthCheck
from app.models.enums import DeploymentStatus, HealthCheckKind, HealthCheckOutcome
from tests.conftest import sign_in
from tests.factories import (
    make_application,
    make_deployment,
    make_environment,
    make_release,
    make_workspace,
    make_workspace_user,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _url(environment: Environment) -> str:
    return f"/api/v1/environments/{environment.id}/health-checks"


def _setup(db_client: AsyncClient, db: Session, role: Role = Role.VIEWER) -> Environment:
    workspace = make_workspace(db)
    environment = make_environment(db, make_application(db, workspace))
    sign_in(db_client, db, make_workspace_user(db, workspace, role).id, workspace.id)
    return environment


def _check(
    db: Session,
    environment: Environment,
    minutes_ago: int,
    *,
    kind: HealthCheckKind = HealthCheckKind.SCHEDULED,
    outcome: HealthCheckOutcome = HealthCheckOutcome.PASS,
    deployment_id: uuid.UUID | None = None,
) -> HealthCheck:
    row = HealthCheck(
        workspace_id=environment.workspace_id,
        environment_id=environment.id,
        deployment_id=deployment_id,
        kind=kind.value,
        outcome=outcome.value,
        checked_at=NOW - timedelta(minutes=minutes_ago),
        http_status=200 if outcome == HealthCheckOutcome.PASS else None,
        response_time_ms=12,
        error_message=None if outcome == HealthCheckOutcome.PASS else "timeout",
    )
    db.add(row)
    db.flush()
    return row


async def test_history_is_newest_first_and_limited(db_client: AsyncClient, db: Session) -> None:
    environment = _setup(db_client, db)
    rows = [_check(db, environment, age) for age in (30, 10, 20)]

    response = await db_client.get(_url(environment), params={"limit": 2})

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [str(rows[1].id), str(rows[2].id)]


async def test_history_shape_carries_the_reason(db_client: AsyncClient, db: Session) -> None:
    environment = _setup(db_client, db)
    _check(db, environment, 1, outcome=HealthCheckOutcome.FAIL)

    item = (await db_client.get(_url(environment))).json()[0]

    assert (item["kind"], item["outcome"], item["error"], item["http_status"]) == (
        "scheduled",
        "fail",
        "timeout",
        None,
    )
    assert item["deployment_id"] is None


async def test_test_rows_are_excluded_unless_asked_for(db_client: AsyncClient, db: Session) -> None:
    environment = _setup(db_client, db)
    scheduled = _check(db, environment, 5)
    test_row = _check(db, environment, 1, kind=HealthCheckKind.TEST)

    default = await db_client.get(_url(environment))
    only_tests = await db_client.get(_url(environment), params={"kind": "test"})

    assert [item["id"] for item in default.json()] == [str(scheduled.id)]
    assert [item["id"] for item in only_tests.json()] == [str(test_row.id)]


async def test_kind_and_deployment_filters(db_client: AsyncClient, db: Session) -> None:
    environment = _setup(db_client, db)
    application = db.get(Application, environment.application_id)
    assert application is not None
    release = make_release(db, application)
    deployment = make_deployment(db, release, environment, DeploymentStatus.VERIFYING)
    verification = _check(
        db, environment, 2, kind=HealthCheckKind.VERIFICATION, deployment_id=deployment.id
    )
    _check(db, environment, 3)

    by_kind = await db_client.get(_url(environment), params={"kind": "verification"})
    by_deployment = await db_client.get(
        _url(environment), params={"deployment_id": str(deployment.id)}
    )
    other = await db_client.get(_url(environment), params={"deployment_id": str(uuid.uuid4())})

    assert [item["id"] for item in by_kind.json()] == [str(verification.id)]
    assert [item["id"] for item in by_deployment.json()] == [str(verification.id)]
    assert other.json() == []


async def test_a_viewer_may_read_and_an_empty_history_is_a_list(
    db_client: AsyncClient, db: Session
) -> None:
    environment = _setup(db_client, db, Role.VIEWER)

    response = await db_client.get(_url(environment))

    assert (response.status_code, response.json()) == (200, [])


async def test_another_workspaces_environment_is_404(db_client: AsyncClient, db: Session) -> None:
    other = _setup(db_client, db)
    _check(db, other, 1)
    mine = make_workspace(db)
    sign_in(db_client, db, make_workspace_user(db, mine, Role.ADMIN).id, mine.id)

    response = await db_client.get(_url(other))

    assert response.status_code == 404


async def test_bad_query_values_are_422(db_client: AsyncClient, db: Session) -> None:
    environment = _setup(db_client, db)

    kind = await db_client.get(_url(environment), params={"kind": "nope"})
    low = await db_client.get(_url(environment), params={"limit": 0})
    high = await db_client.get(_url(environment), params={"limit": 101})

    assert (kind.status_code, low.status_code, high.status_code) == (422, 422, 422)
