"""Rollbacks (SCRUM-71): ``GET /environments/{id}/rollback-candidates`` and ``POST /rollbacks``.
A rollback is a new deployment that replaces the current one and never modifies it. The failure
paths with the worker are in ``test_rollback_failure_paths.py``.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import (
    Application,
    AuditLog,
    Deployment,
    DeploymentEvent,
    Environment,
    Job,
    Release,
    Workspace,
)
from app.models.enums import DeploymentStatus, EnvironmentType, EventSource, OperationType
from app.schemas.jobs import JobKind
from app.services import deployment_service
from app.services.audit import Actor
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

ORIGIN = {"Origin": SITE_ORIGIN}
E = EnvironmentType
ROLLBACKS = "/api/v1/rollbacks"


@dataclass
class World:
    application: Application
    environments: dict[EnvironmentType, Environment]
    production: Environment
    good: Release  # succeeded in production earlier
    bad: Release  # the current, unhealthy release
    bad_deployment: Deployment

    @property
    def workspace_id(self) -> uuid.UUID:
        return self.application.workspace_id


def _world(db: Session, workspace: Workspace | None = None) -> World:
    application = make_application(db, workspace or make_workspace(db))
    environments = make_standard_environments(db, application)
    production = environments[E.PRODUCTION]
    good = make_release(db, application)
    bad = make_release(db, application)
    make_deployment(db, good, production, DeploymentStatus.SUCCEEDED)
    bad_deployment = make_deployment(db, bad, production, DeploymentStatus.UNHEALTHY)
    production.current_deployment_id = bad_deployment.id
    db.flush()
    return World(application, environments, production, good, bad, bad_deployment)


def _as(client: AsyncClient, db: Session, workspace_id: uuid.UUID, role: Role) -> uuid.UUID:
    user = make_workspace_user(db, db.get(Workspace, workspace_id), role)  # type: ignore[arg-type]
    sign_in(client, db, user.id, workspace_id)
    return user.id


def _body(environment: Environment, release: Release, **extra: Any) -> dict[str, Any]:
    return {
        "environment_id": str(environment.id),
        "release_id": str(release.id),
        "reason": "Back to the last good build",
        **extra,
    }


def _candidates_url(environment: Environment) -> str:
    return f"/api/v1/environments/{environment.id}/rollback-candidates"


# --- POST /rollbacks --------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.ADMIN, Role.DEVELOPER])
async def test_a_rollback_is_queued_as_a_new_deployment(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    world = _world(db)
    user_id = _as(db_client, db, world.workspace_id, role)

    response = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.good), headers=ORIGIN
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert (body["status"], body["operation_type"]) == ("queued", "rollback")
    assert body["rollback_of_deployment_id"] == str(world.bad_deployment.id)
    assert (body["release_id"], body["reason"]) == (
        str(world.good.id),
        "Back to the last good build",
    )
    assert body["id"] != str(world.bad_deployment.id)
    deployment_id = uuid.UUID(body["id"])
    job = db.scalars(
        select(Job).where(Job.dedupe_key == f"deployment.dispatch:{deployment_id}")
    ).one()
    assert job.kind == JobKind.DISPATCH_DEPLOYMENT.value
    audit = db.scalars(select(AuditLog).where(AuditLog.target_id == deployment_id)).one()
    assert (audit.action, audit.actor_id) == ("deployment.requested", user_id)
    assert audit.details_json["operation_type"] == "rollback"
    assert audit.details_json["rollback_of_deployment_id"] == str(world.bad_deployment.id)
    event = db.scalars(
        select(DeploymentEvent).where(DeploymentEvent.deployment_id == deployment_id)
    ).one()
    assert event.details["rollback_of_deployment_id"] == str(world.bad_deployment.id)


async def test_the_replaced_deployment_is_left_untouched(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    original = world.bad_deployment
    original.error_summary = "health check failed"
    db.flush()
    snapshot = (
        original.status,
        original.finished_at,
        original.error_code,
        original.error_summary,
        original.reason,
        original.operation_type,
    )
    events_before = db.scalars(
        select(DeploymentEvent).where(DeploymentEvent.deployment_id == original.id)
    ).all()
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)

    response = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.good), headers=ORIGIN
    )

    assert response.status_code == 202
    db.refresh(original)
    db.refresh(world.production)
    assert snapshot == (
        original.status,
        original.finished_at,
        original.error_code,
        original.error_summary,
        original.reason,
        original.operation_type,
    )
    assert db.scalars(
        select(DeploymentEvent).where(DeploymentEvent.deployment_id == original.id)
    ).all() == list(events_before)
    # The environment keeps pointing at it until the rollback is verified.
    assert world.production.current_deployment_id == original.id


async def test_a_gated_rollback_waits_for_approval_without_a_job(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    world.production.policy = {**world.production.policy, "rollback_requires_approval": True}
    db.flush()
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    before = datetime.now(UTC)

    response = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.good), headers=ORIGIN
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert (body["status"], body["operation_type"]) == ("awaiting_approval", "rollback")
    deployment = db.get(Deployment, uuid.UUID(body["id"]))
    assert deployment is not None
    assert deployment.policy_snapshot["rollback_requires_approval"] is True
    assert deployment.approval_expires_at is not None
    ttl = timedelta(hours=deployment.policy_snapshot["approval_ttl_hours"])
    assert abs(deployment.approval_expires_at - (before + ttl)) < timedelta(minutes=1)
    assert deployment.base_deployment_id == world.bad_deployment.id
    assert db.scalars(select(Job).where(Job.dedupe_key.like("deployment.dispatch:%"))).all() == []


async def test_a_second_gated_rollback_is_409_and_writes_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    world.production.policy = {**world.production.policy, "rollback_requires_approval": True}
    db.flush()
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    first = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.good), headers=ORIGIN
    )
    assert first.status_code == 202, first.text
    before = table_counts(db)

    second = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.good), headers=ORIGIN
    )

    assert second.status_code == 409
    error = second.json()["error"]
    assert (error["code"], error["details"]) == (
        "rollback_pending",
        {"deployment_id": first.json()["id"]},
    )
    assert table_counts(db) == before


@pytest.mark.parametrize("why", ["expired", "stale"])
async def test_a_gated_rollback_that_can_no_longer_be_decided_blocks_nothing(
    db_client: AsyncClient, db: Session, why: str
) -> None:
    world = _world(db)
    world.production.policy = {**world.production.policy, "rollback_requires_approval": True}
    db.flush()
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    first = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.good), headers=ORIGIN
    )
    assert first.status_code == 202, first.text
    waiting = db.get(Deployment, uuid.UUID(first.json()["id"]))
    assert waiting is not None
    if why == "expired":  # past its TTL, not yet swept
        waiting.approval_expires_at = datetime.now(UTC) - timedelta(minutes=1)
    else:  # the environment moved on since the request
        newer = make_deployment(db, world.bad, world.production, DeploymentStatus.UNHEALTHY)
        world.production.current_deployment_id = newer.id
    db.flush()

    second = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.good), headers=ORIGIN
    )

    assert second.status_code == 202, second.text
    assert second.json()["status"] == "awaiting_approval"


async def test_an_approved_gated_rollback_is_queued_with_one_dispatch_job(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    staging = world.environments[E.STAGING]
    # Promotion doesn't apply to a rollback, so the inbox shows no evidence even when it exists.
    make_deployment(db, world.good, staging, DeploymentStatus.SUCCEEDED)
    world.production.policy = {
        **world.production.policy,
        "rollback_requires_approval": True,
        "min_approvals": 1,
        "promote_from_environment_id": str(staging.id),
    }
    db.flush()
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    requested = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.good), headers=ORIGIN
    )
    assert requested.status_code == 202, requested.text
    deployment_id = requested.json()["id"]
    _as(db_client, db, world.workspace_id, Role.REVIEWER)

    (item,) = (await db_client.get("/api/v1/approvals")).json()["items"]
    decided = await db_client.post(
        f"/api/v1/deployments/{deployment_id}/decisions",
        json={"decision": "approve"},
        headers=ORIGIN,
    )

    assert item["deployment_id"] == deployment_id
    assert item["promotion"] is None
    assert decided.status_code == 201, decided.text
    deployment = db.get(Deployment, uuid.UUID(deployment_id))
    assert deployment is not None
    db.refresh(deployment)
    assert deployment.status == DeploymentStatus.QUEUED.value
    jobs = db.scalars(select(Job).where(Job.kind == JobKind.DISPATCH_DEPLOYMENT.value)).all()
    assert [j.dedupe_key for j in jobs] == [f"deployment.dispatch:{deployment_id}"]


async def test_an_ungated_rollback_ignores_requires_approval(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    assert world.production.policy["requires_approval"] is True  # production's default
    _as(db_client, db, world.workspace_id, Role.ADMIN)

    response = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.good), headers=ORIGIN
    )

    assert response.status_code == 202
    assert response.json()["status"] == "queued"


@pytest.mark.parametrize("role", [Role.VIEWER, Role.REVIEWER])
async def test_viewers_and_reviewers_cannot_roll_back(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    world = _world(db)
    _as(db_client, db, world.workspace_id, role)
    before = table_counts(db)

    response = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.good), headers=ORIGIN
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert table_counts(db) == before


async def test_another_workspaces_environment_and_release_are_404(
    db_client: AsyncClient, db: Session
) -> None:
    mine = _world(db)
    theirs = _world(db)
    _as(db_client, db, mine.workspace_id, Role.ADMIN)
    before = table_counts(db)

    foreign_environment = await db_client.post(
        ROLLBACKS, json=_body(theirs.production, mine.good), headers=ORIGIN
    )
    foreign_release = await db_client.post(
        ROLLBACKS, json=_body(mine.production, theirs.good), headers=ORIGIN
    )

    assert (foreign_environment.status_code, foreign_release.status_code) == (404, 404)
    assert table_counts(db) == before


async def test_a_release_with_no_success_here_is_422(db_client: AsyncClient, db: Session) -> None:
    world = _world(db)
    never = make_release(db, world.application)
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await db_client.post(ROLLBACKS, json=_body(world.production, never), headers=ORIGIN)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "rollback_target_ineligible"
    assert error["details"] == {"reason": "not_succeeded_here"}
    assert table_counts(db) == before


async def test_the_current_release_is_422(db_client: AsyncClient, db: Session) -> None:
    world = _world(db)
    make_deployment(db, world.bad, world.environments[E.STAGING], DeploymentStatus.SUCCEEDED)
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)

    response = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.bad), headers=ORIGIN
    )

    assert response.status_code == 422
    assert response.json()["error"]["details"] == {"reason": "current"}


async def test_an_environment_with_no_current_deployment_is_422(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    world.production.current_deployment_id = None
    db.flush()
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)

    response = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.good), headers=ORIGIN
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "nothing_to_roll_back"


async def test_a_release_of_another_application_is_422(db_client: AsyncClient, db: Session) -> None:
    world = _world(db)
    other = make_release(db, make_application(db, db.get(Workspace, world.workspace_id)))  # type: ignore[arg-type]
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)

    response = await db_client.post(ROLLBACKS, json=_body(world.production, other), headers=ORIGIN)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "environment_mismatch"


async def test_a_busy_environment_is_409(db_client: AsyncClient, db: Session) -> None:
    world = _world(db)
    make_deployment(
        db, make_release(db, world.application), world.production, DeploymentStatus.QUEUED
    )
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await db_client.post(
        ROLLBACKS, json=_body(world.production, world.good), headers=ORIGIN
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "environment_busy"
    assert table_counts(db) == before


async def test_a_reason_is_required(db_client: AsyncClient, db: Session) -> None:
    world = _world(db)
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    body = _body(world.production, world.good)
    del body["reason"]

    missing = await db_client.post(ROLLBACKS, json=body, headers=ORIGIN)
    empty = await db_client.post(ROLLBACKS, json={**body, "reason": ""}, headers=ORIGIN)
    blank = await db_client.post(ROLLBACKS, json={**body, "reason": "   "}, headers=ORIGIN)

    assert (missing.status_code, empty.status_code, blank.status_code) == (422, 422, 422)


# --- GET /environments/{id}/rollback-candidates -----------------------------------------------


async def test_candidates_are_the_releases_that_succeeded_here(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    now = datetime.now(UTC)
    older = make_release(db, world.application)
    older_deployment = make_deployment(db, older, world.production, DeploymentStatus.SUCCEEDED)
    older_deployment.finished_at = now - timedelta(days=2)
    newer_deployment = db.scalars(
        select(Deployment).where(
            Deployment.release_id == world.good.id, Deployment.environment_id == world.production.id
        )
    ).one()
    newer_deployment.finished_at = now - timedelta(days=1)
    # Never eligible here: succeeded only in staging, failed in production, and the current one.
    staged = make_release(db, world.application)
    make_deployment(db, staged, world.environments[E.STAGING], DeploymentStatus.SUCCEEDED)
    failed = make_release(db, world.application)
    make_deployment(db, failed, world.production, DeploymentStatus.FAILED)
    make_deployment(db, world.bad, world.production, DeploymentStatus.SUCCEEDED).finished_at = now
    db.flush()
    _as(db_client, db, world.workspace_id, Role.VIEWER)

    response = await db_client.get(_candidates_url(world.production))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["environment_id"] == str(world.production.id)
    assert body["current"] == {
        "deployment_id": str(world.bad_deployment.id),
        "release_id": str(world.bad.id),
        "version": world.bad.version,
        "image_digest": world.bad.image_digest,
        "status": "unhealthy",
    }
    assert [item["release_id"] for item in body["items"]] == [str(world.good.id), str(older.id)]
    first = body["items"][0]
    assert first["version"] == world.good.version
    assert first["image_digest"] == world.good.image_digest
    assert first["commit_sha"] == world.good.commit_sha
    assert first["deployment_id"] == str(newer_deployment.id)


async def test_a_release_with_two_successes_is_listed_once(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    make_deployment(db, world.good, world.production, DeploymentStatus.SUCCEEDED)
    _as(db_client, db, world.workspace_id, Role.VIEWER)

    response = await db_client.get(_candidates_url(world.production))

    assert [item["release_id"] for item in response.json()["items"]] == [str(world.good.id)]


async def test_an_environment_with_nothing_to_roll_back_to_lists_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    staging = world.environments[E.STAGING]
    _as(db_client, db, world.workspace_id, Role.VIEWER)

    response = await db_client.get(_candidates_url(staging))

    assert response.status_code == 200
    assert response.json() == {"environment_id": str(staging.id), "current": None, "items": []}


async def test_another_workspaces_environment_candidates_are_404(
    db_client: AsyncClient, db: Session
) -> None:
    mine = _world(db)
    theirs = _world(db)
    _as(db_client, db, mine.workspace_id, Role.ADMIN)

    response = await db_client.get(_candidates_url(theirs.production))

    assert response.status_code == 404


# --- create_deployment -------------------------------------------------------------------------


def test_create_deployment_ties_the_rollback_link_to_the_operation_type(db: Session) -> None:
    world = _world(db)
    actor = Actor.system(world.workspace_id)

    def create(**kwargs: Any) -> Deployment:
        return deployment_service.create_deployment(
            db,
            release=world.good,
            environment=world.environments[E.DEVELOPMENT],
            status=DeploymentStatus.QUEUED,
            actor=actor,
            source=EventSource.USER,
            **kwargs,
        )

    with pytest.raises(ValueError, match="rollback_of_deployment_id"):
        create(operation_type=OperationType.ROLLBACK)
    with pytest.raises(ValueError, match="rollback_of_deployment_id"):
        create(rollback_of_deployment_id=world.bad_deployment.id)
