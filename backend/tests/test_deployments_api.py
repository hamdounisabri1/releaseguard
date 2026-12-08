"""``POST /deployments`` (SCRUM-46): who may request, promotion evidence, approval-gated
environments, scoping and the one-active-deployment rule; plus the Sprint 2 verify placeholder.
"""

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import Application, AuditLog, Deployment, Environment, Job, Release, Workspace
from app.models.enums import ApplicationStatus, DeploymentStatus, EnvironmentType, EventSource
from app.schemas.jobs import JobKind
from app.services import deployment_service
from app.services.audit import Actor
from app.worker.handlers.deployments import verify_spec
from app.worker.runner import Worker, WorkerConfig
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import (
    make_application,
    make_deployment,
    make_release,
    make_standard_environments,
    make_workspace,
    make_workspace_user,
)
from tests.snapshots import table_counts

URL = "/api/v1/deployments"
ORIGIN = {"Origin": SITE_ORIGIN}
E = EnvironmentType


def _setup(
    db: Session, workspace: Workspace | None = None
) -> tuple[Application, dict[EnvironmentType, Environment], Release]:
    application = make_application(db, workspace or make_workspace(db))
    environments = make_standard_environments(db, application)
    return application, environments, make_release(db, application)


def _as(client: AsyncClient, db: Session, workspace_id: uuid.UUID, role: Role) -> uuid.UUID:
    user = make_workspace_user(db, db.get(Workspace, workspace_id), role)  # type: ignore[arg-type]
    sign_in(client, db, user.id, workspace_id)
    return user.id


def _body(release: Release, environment: Environment, **extra: Any) -> dict[str, Any]:
    return {"release_id": str(release.id), "environment_id": str(environment.id), **extra}


def _succeeded_in(db: Session, release: Release, environment: Environment) -> None:
    make_deployment(db, release, environment, DeploymentStatus.SUCCEEDED)


@pytest.mark.parametrize("role", [Role.ADMIN, Role.DEVELOPER])
async def test_a_promoted_release_is_queued_for_staging(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    application, environments, release = _setup(db)
    _succeeded_in(db, release, environments[E.DEVELOPMENT])
    user_id = _as(db_client, db, application.workspace_id, role)

    response = await db_client.post(
        URL, json=_body(release, environments[E.STAGING], reason="QA run"), headers=ORIGIN
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert (body["status"], body["operation_type"]) == ("queued", "deploy")
    assert (body["requested_by"], body["reason"]) == (str(user_id), "QA run")
    assert body["workflow_run_id"] is None
    deployment_id = uuid.UUID(body["id"])
    job = db.scalars(
        select(Job).where(Job.dedupe_key == f"deployment.dispatch:{deployment_id}")
    ).one()
    assert job.kind == JobKind.DISPATCH_DEPLOYMENT.value
    audit = db.scalars(select(AuditLog).where(AuditLog.target_id == deployment_id)).one()
    assert (audit.action, audit.actor_id) == ("deployment.queued", user_id)


async def test_development_needs_no_promotion(db_client: AsyncClient, db: Session) -> None:
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )
    assert response.status_code == 202


@pytest.mark.parametrize("role", [Role.REVIEWER, Role.VIEWER])
async def test_reviewers_and_viewers_cannot_request(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, role)

    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )

    assert response.status_code == 403
    assert db.scalars(select(Deployment).where(Deployment.release_id == release.id)).all() == []


async def test_another_workspaces_release_or_environment_is_404(
    db_client: AsyncClient, db: Session
) -> None:
    _, other_environments, other_release = _setup(db)
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, Role.ADMIN)

    foreign_release = await db_client.post(
        URL, json=_body(other_release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )
    foreign_environment = await db_client.post(
        URL, json=_body(release, other_environments[E.DEVELOPMENT]), headers=ORIGIN
    )

    assert foreign_release.status_code == 404
    assert foreign_environment.status_code == 404


async def test_an_environment_of_another_application_is_422(
    db_client: AsyncClient, db: Session
) -> None:
    application, _, release = _setup(db)
    _, sibling_environments, _ = _setup(db, db.get(Workspace, application.workspace_id))
    _as(db_client, db, application.workspace_id, Role.ADMIN)

    response = await db_client.post(
        URL, json=_body(release, sibling_environments[E.DEVELOPMENT]), headers=ORIGIN
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "environment_mismatch"


async def test_staging_without_a_succeeded_development_deployment_is_refused(
    db_client: AsyncClient, db: Session
) -> None:
    application, environments, release = _setup(db)
    # A failed attempt is no evidence.
    make_deployment(db, release, environments[E.DEVELOPMENT], DeploymentStatus.FAILED)
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)

    response = await db_client.post(
        URL, json=_body(release, environments[E.STAGING]), headers=ORIGIN
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "promotion_required"
    assert error["details"]["promote_from_environment_id"] == str(environments[E.DEVELOPMENT].id)


async def test_production_waits_for_approval_with_the_policy_frozen(
    db_client: AsyncClient, db: Session
) -> None:
    application, environments, release = _setup(db)
    _succeeded_in(db, release, environments[E.STAGING])
    user_id = _as(db_client, db, application.workspace_id, Role.ADMIN)
    before = datetime.now(UTC)

    response = await db_client.post(
        URL, json=_body(release, environments[E.PRODUCTION]), headers=ORIGIN
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "awaiting_approval"
    deployment = db.get(Deployment, uuid.UUID(body["id"]))
    assert deployment is not None
    assert deployment.policy_snapshot["requires_approval"] is True
    assert deployment.approval_expires_at is not None
    ttl = timedelta(hours=deployment.policy_snapshot["approval_ttl_hours"])
    assert abs(deployment.approval_expires_at - (before + ttl)) < timedelta(minutes=1)
    # Nothing is dispatched until a reviewer approves.
    assert db.scalars(select(Job).where(Job.dedupe_key.like("deployment.dispatch:%"))).all() == []
    audit = db.scalars(select(AuditLog).where(AuditLog.target_id == deployment.id)).one()
    assert (audit.action, audit.actor_id) == ("deployment.awaiting_approval", user_id)


async def test_a_busy_environment_is_409(db_client: AsyncClient, db: Session) -> None:
    application, environments, release = _setup(db)
    make_deployment(
        db, make_release(db, application), environments[E.DEVELOPMENT], DeploymentStatus.QUEUED
    )
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "environment_busy"
    assert table_counts(db) == before  # refused by the index: no deployment, event, audit or job


async def test_an_archived_application_is_409(db_client: AsyncClient, db: Session) -> None:
    application, environments, release = _setup(db)
    application.status = ApplicationStatus.ARCHIVED.value
    db.flush()
    _as(db_client, db, application.workspace_id, Role.ADMIN)

    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "application_archived"


@pytest.mark.parametrize(
    "extra",
    [{"reason": "x" * 501}, {"status": "succeeded"}, {"workflow_run_id": 1}],
    ids=["long-reason", "status", "run-id"],
)
async def test_a_request_cannot_carry_more_than_its_fields(
    db_client: AsyncClient, db: Session, extra: dict[str, Any]
) -> None:
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, Role.ADMIN)
    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT], **extra), headers=ORIGIN
    )
    assert response.status_code == 422


# --- Verification placeholder (until Sprint 4) ----------------------------------------------


async def test_verifying_moves_to_succeeded_until_health_checks_exist(db: Session) -> None:
    application, environments, release = _setup(db)
    deployment = make_deployment(
        db, release, environments[E.DEVELOPMENT], DeploymentStatus.DEPLOYING
    )
    deployment_service.transition(
        db,
        deployment,
        DeploymentStatus.VERIFYING,
        actor=Actor.system(application.workspace_id),
        source=EventSource.WEBHOOK,
    )
    db.commit()
    worker = Worker(
        session=lambda: nullcontext(db),
        jobs={JobKind.VERIFY_DEPLOYMENT.value: verify_spec()},
        config=WorkerConfig(),
        clock=lambda: datetime.now(UTC),
    )

    assert await worker.run_once() == 1

    db.expire_all()
    row = db.get(Deployment, deployment.id)
    assert row is not None
    assert (row.status, row.error_code) == ("succeeded", None)
    assert row.finished_at is not None
    environment = db.get(Environment, environments[E.DEVELOPMENT].id)
    assert environment is not None and environment.current_deployment_id == deployment.id
