"""Rollback failure paths (SCRUM-77): every refusal writes nothing, a rollback whose workflow
fails or whose verification ends Unhealthy leaves the replaced deployment untouched, and a
gated rollback that is rejected never dispatches. The happy path and the candidate list are in
``test_rollbacks.py``.
"""

import json
import uuid
from dataclasses import dataclass
from typing import Any

import pytest
import respx
from httpx import AsyncClient, Response
from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import Deployment, DeploymentEvent, Environment, Job, Release, Workspace
from app.models.enums import DeploymentStatus, EnvironmentType, EventSource, OperationType
from app.services import deployment_service
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import (
    Pipeline,
    make_application,
    make_deployment,
    make_environment,
    make_pipeline,
    make_release,
    make_workspace_user,
)
from tests.github_fakes import token_route
from tests.snapshots import table_counts
from tests.test_dispatch import (
    Clock,
    _dispatch_route,
    _fresh,
    _ok,
    _runs_route,
    _worker,
)
from tests.test_verification import URL, _public, _run_checks

ORIGIN = {"Origin": SITE_ORIGIN}
ROLLBACKS = "/api/v1/rollbacks"
E = EnvironmentType


@dataclass
class World:
    pipeline: Pipeline
    good: Release
    bad: Release
    bad_deployment: Deployment

    @property
    def production(self) -> Environment:
        return self.pipeline.environment

    @property
    def workspace_id(self) -> uuid.UUID:
        return self.pipeline.workspace.id


def _world(db: Session) -> World:
    """Production whose current release (``bad``) is Unhealthy; ``good`` succeeded there before."""
    pipeline = make_pipeline(db, environment_type=E.PRODUCTION)
    production = pipeline.environment
    production.health_url = URL
    good = pipeline.release
    bad = make_release(db, pipeline.application)
    make_deployment(db, good, production, DeploymentStatus.SUCCEEDED)
    bad_deployment = make_deployment(db, bad, production, DeploymentStatus.UNHEALTHY)
    production.current_deployment_id = bad_deployment.id
    db.flush()
    return World(pipeline, good, bad, bad_deployment)


def _as(client: AsyncClient, db: Session, workspace_id: uuid.UUID, role: Role) -> None:
    user = make_workspace_user(db, db.get(Workspace, workspace_id), role)  # type: ignore[arg-type]
    sign_in(client, db, user.id, workspace_id)


def _body(environment: Environment, release: Release) -> dict[str, Any]:
    return {
        "environment_id": str(environment.id),
        "release_id": str(release.id),
        "reason": "Back to the last good build",
    }


async def _post(client: AsyncClient, environment: Environment, release: Release) -> Response:
    return await client.post(ROLLBACKS, json=_body(environment, release), headers=ORIGIN)


def _original_state(db: Session, world: World) -> tuple[Any, ...]:
    """Every column of the original, its number of events, and the current deployment (last)."""
    db.expire_all()
    original = db.get(Deployment, world.bad_deployment.id)
    environment = db.get(Environment, world.production.id)
    assert original is not None and environment is not None
    events = db.scalar(
        select(func.count())
        .select_from(DeploymentEvent)
        .where(DeploymentEvent.deployment_id == original.id)
    )
    columns = {c.key: getattr(original, c.key) for c in inspect(Deployment).column_attrs}
    return columns, events, environment.current_deployment_id


async def _queue_rollback(client: AsyncClient, db: Session, world: World) -> Deployment:
    _as(client, db, world.workspace_id, Role.DEVELOPER)
    response = await _post(client, world.production, world.good)
    assert response.status_code == 202, response.text
    deployment = db.get(Deployment, uuid.UUID(response.json()["id"]))
    assert deployment is not None
    return deployment


# --- refusals write nothing -------------------------------------------------------------------


async def test_a_release_that_never_succeeded_here_is_refused_and_writes_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    never = make_release(db, world.pipeline.application)
    make_deployment(db, never, world.production, DeploymentStatus.FAILED)
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await _post(db_client, world.production, never)

    assert response.status_code == 422
    assert response.json()["error"]["details"] == {"reason": "not_succeeded_here"}
    assert table_counts(db) == before


async def test_a_release_that_succeeded_only_in_another_environment_is_refused(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    staging = make_environment(db, world.pipeline.application, E.STAGING)
    elsewhere = make_release(db, world.pipeline.application)
    make_deployment(db, elsewhere, staging, DeploymentStatus.SUCCEEDED)
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await _post(db_client, world.production, elsewhere)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "rollback_target_ineligible"
    assert table_counts(db) == before


async def test_rolling_back_to_the_current_release_is_refused_and_writes_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    make_deployment(db, world.bad, world.production, DeploymentStatus.SUCCEEDED)
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await _post(db_client, world.production, world.bad)

    assert response.status_code == 422
    assert response.json()["error"]["details"] == {"reason": "current"}
    assert table_counts(db) == before


async def test_a_release_of_another_application_is_refused_and_writes_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    workspace = db.get(Workspace, world.workspace_id)
    assert workspace is not None
    other = make_release(db, make_application(db, workspace))
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await _post(db_client, world.production, other)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "environment_mismatch"
    assert table_counts(db) == before


async def test_an_environment_with_no_current_deployment_is_refused_and_writes_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    world.production.current_deployment_id = None
    db.flush()
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await _post(db_client, world.production, world.good)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "nothing_to_roll_back"
    assert table_counts(db) == before


async def test_a_second_rollback_while_one_is_queued_is_409(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    await _queue_rollback(db_client, db, world)
    before = table_counts(db)

    response = await _post(db_client, world.production, world.good)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "environment_busy"
    assert table_counts(db) == before


async def test_a_rollback_during_an_active_deployment_is_409(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    make_deployment(
        db,
        make_release(db, world.pipeline.application),
        world.production,
        DeploymentStatus.DEPLOYING,
    )
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await _post(db_client, world.production, world.good)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "environment_busy"
    assert table_counts(db) == before


@pytest.mark.parametrize("role", [Role.VIEWER, Role.REVIEWER])
async def test_viewer_and_reviewer_get_403_and_nothing_is_written(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    world = _world(db)
    _as(db_client, db, world.workspace_id, role)
    before = table_counts(db)

    response = await _post(db_client, world.production, world.good)

    assert response.status_code == 403
    assert table_counts(db) == before


async def test_another_workspace_gets_404_and_nothing_is_written(
    db_client: AsyncClient, db: Session
) -> None:
    mine = _world(db)
    theirs = _world(db)
    _as(db_client, db, mine.workspace_id, Role.ADMIN)
    before = table_counts(db)

    response = await _post(db_client, theirs.production, theirs.good)

    assert response.status_code == 404
    assert table_counts(db) == before


# --- the rollback's own workflow fails --------------------------------------------------------


async def test_a_failed_rollback_workflow_leaves_the_original_untouched_and_can_be_retried(
    db_client: AsyncClient, db: Session, gh: respx.MockRouter
) -> None:
    world = _world(db)
    assert world.pipeline.integration is not None
    original_before = _original_state(db, world)
    rollback = await _queue_rollback(db_client, db, world)
    token_route(gh, world.pipeline.integration.installation_id)
    route = _dispatch_route(gh, world.pipeline).mock(return_value=_ok(77))

    assert await _worker(db, Clock()).run_once() == 1

    dispatched = json.loads(route.calls[0].request.content)["inputs"]
    assert dispatched["image_digest"] == world.good.image_digest
    assert dispatched["deployment_id"] == str(rollback.id)
    assert dispatched["release_id"] == str(world.good.id)
    assert _fresh(db, rollback).status == "deploying"

    deployment_service.apply_run_result(
        db, _fresh(db, rollback), "failure", source=EventSource.WEBHOOK
    )
    db.flush()

    failed = _fresh(db, rollback)
    assert (failed.status, failed.error_code) == ("failed", "run_failed")
    assert failed.operation_type == OperationType.ROLLBACK.value
    assert _original_state(db, world) == original_before

    # The environment is free again: a new rollback can be requested.
    again = await _post(db_client, world.production, world.good)
    assert again.status_code == 202, again.text
    assert again.json()["id"] != str(rollback.id)


async def test_a_rollback_that_ends_unhealthy_leaves_the_original_untouched(
    db_client: AsyncClient, db: Session, gh: respx.MockRouter
) -> None:
    world = _world(db)
    assert world.pipeline.integration is not None
    original_before = _original_state(db, world)
    rollback = await _queue_rollback(db_client, db, world)
    token_route(gh, world.pipeline.integration.installation_id)
    _dispatch_route(gh, world.pipeline).mock(return_value=_ok(78))
    _runs_route(gh, world.pipeline)
    await _worker(db, Clock()).run_once()
    deployment_service.apply_run_result(
        db, _fresh(db, rollback), "success", source=EventSource.WEBHOOK
    )
    db.flush()
    assert _fresh(db, rollback).status == "verifying"

    with respx.mock:
        respx.get("https://93.184.216.34/ready").respond(503)
        await _run_checks(db, _fresh(db, rollback), 10, resolver=_public)

    assert _fresh(db, rollback).status == "unhealthy"
    assert _original_state(db, world)[:2] == original_before[:2]


# --- an approval-gated rollback that is rejected ----------------------------------------------


async def test_a_rejected_gated_rollback_never_dispatches(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    world.production.policy = {**world.production.policy, "rollback_requires_approval": True}
    db.flush()
    original_before = _original_state(db, world)
    _as(db_client, db, world.workspace_id, Role.DEVELOPER)
    created = await _post(db_client, world.production, world.good)
    assert created.status_code == 202, created.text
    assert created.json()["status"] == "awaiting_approval"
    rollback_id = created.json()["id"]
    _as(db_client, db, world.workspace_id, Role.REVIEWER)

    response = await db_client.post(
        f"/api/v1/deployments/{rollback_id}/decisions",
        json={"decision": "reject", "comment": "not now"},
        headers=ORIGIN,
    )

    assert response.status_code in (200, 201), response.text
    db.expire_all()
    rollback = db.get(Deployment, uuid.UUID(rollback_id))
    assert rollback is not None
    assert rollback.status == "rejected"
    assert db.scalars(select(Job).where(Job.dedupe_key.like("deployment.dispatch:%"))).all() == []
    assert _original_state(db, world) == original_before
