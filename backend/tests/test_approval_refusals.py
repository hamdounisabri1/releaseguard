"""Approval refusals (SCRUM-65): expired, stale, repeated and busy-environment decisions, and
min_approvals. Every refusal leaves the request Awaiting approval with no new decision, no
dispatch job and no ``deployment.approved`` audit entry.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import (
    ApprovalDecision,
    AuditLog,
    Deployment,
    Environment,
    Job,
    Release,
    User,
    Workspace,
)
from app.models.enums import DeploymentStatus, EnvironmentType
from app.worker.sweeps import expire_approvals
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import (
    make_application,
    make_approval_request,
    make_deployment,
    make_release,
    make_standard_environments,
    make_workspace,
    make_workspace_user,
)

ORIGIN = {"Origin": SITE_ORIGIN}
E = EnvironmentType


@dataclass
class World:
    workspace: Workspace
    application: Any
    production: Environment
    release: Release
    requester: User
    deployment: Deployment

    @property
    def url(self) -> str:
        return _url(self.deployment)


def _url(deployment: Deployment) -> str:
    return f"/api/v1/deployments/{deployment.id}/decisions"


def _world(db: Session, **request: Any) -> World:
    application = make_application(db, make_workspace(db))
    environments = make_standard_environments(db, application)
    workspace = db.get(Workspace, application.workspace_id)
    assert workspace is not None
    release = make_release(db, application)
    requester = make_workspace_user(db, workspace, Role.DEVELOPER)
    production = environments[E.PRODUCTION]
    deployment = make_approval_request(db, release, production, requested_by=requester, **request)
    return World(workspace, application, production, release, requester, deployment)


def _sign_in_as(client: AsyncClient, db: Session, world: World, role: Role) -> User:
    user = make_workspace_user(db, world.workspace, role)
    sign_in(client, db, user.id, world.workspace.id)
    return user


async def _decide(client: AsyncClient, deployment: Deployment) -> Any:
    return await client.post(_url(deployment), json={"decision": "approve"}, headers=ORIGIN)


def _decisions(db: Session, deployment: Deployment) -> list[ApprovalDecision]:
    return list(
        db.scalars(select(ApprovalDecision).where(ApprovalDecision.deployment_id == deployment.id))
    )


def _dispatch_jobs(db: Session, deployment: Deployment) -> list[Job]:
    return list(
        db.scalars(select(Job).where(Job.dedupe_key == f"deployment.dispatch:{deployment.id}"))
    )


def _approved_audits(db: Session, deployment: Deployment) -> list[str]:
    return list(
        db.scalars(
            select(AuditLog.action).where(
                AuditLog.target_id == deployment.id, AuditLog.action == "deployment.approved"
            )
        )
    )


def _assert_untouched(
    db: Session, deployment: Deployment, *, decisions: int = 0, status: str = "awaiting_approval"
) -> None:
    db.refresh(deployment)
    assert deployment.status == status
    assert len(_decisions(db, deployment)) == decisions
    assert _dispatch_jobs(db, deployment) == []
    assert _approved_audits(db, deployment) == []


async def test_a_request_past_its_expiry_is_refused_even_before_the_sweep(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db, expires_at=datetime.now(UTC) - timedelta(minutes=1))
    _sign_in_as(db_client, db, world, Role.REVIEWER)

    response = await _decide(db_client, world.deployment)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "approval_expired"
    _assert_untouched(db, world.deployment)


async def test_a_request_expired_by_the_sweep_is_refused(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db, expires_at=datetime.now(UTC) - timedelta(minutes=1))
    assert expire_approvals(db, datetime.now(UTC)) == 1
    _sign_in_as(db_client, db, world, Role.REVIEWER)

    response = await _decide(db_client, world.deployment)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "approval_expired"
    _assert_untouched(db, world.deployment, status="expired")


async def test_a_request_whose_environment_moved_on_is_stale(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    live = make_deployment(
        db, make_release(db, world.application), world.production, DeploymentStatus.SUCCEEDED
    )
    world.production.current_deployment_id = live.id
    db.flush()
    _sign_in_as(db_client, db, world, Role.REVIEWER)

    response = await _decide(db_client, world.deployment)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "approval_stale"
    _assert_untouched(db, world.deployment)


async def test_the_same_reviewer_cannot_count_twice_toward_min_approvals(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db, min_approvals=2)
    _sign_in_as(db_client, db, world, Role.REVIEWER)
    assert (await _decide(db_client, world.deployment)).status_code == 201

    response = await _decide(db_client, world.deployment)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_decided"
    _assert_untouched(db, world.deployment, decisions=1)


async def test_approving_while_another_deployment_is_deploying_is_refused(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    busy = make_deployment(
        db, make_release(db, world.application), world.production, DeploymentStatus.DEPLOYING
    )
    _sign_in_as(db_client, db, world, Role.REVIEWER)

    response = await _decide(db_client, world.deployment)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "environment_busy"
    _assert_untouched(db, world.deployment)
    db.refresh(busy)
    assert busy.status == "deploying"
    assert _decisions(db, busy) == []


async def test_only_one_of_two_requests_in_an_environment_gets_queued(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    second = make_approval_request(
        db, make_release(db, world.application), world.production, requested_by=world.requester
    )
    _sign_in_as(db_client, db, world, Role.REVIEWER)

    first_response = await _decide(db_client, world.deployment)
    second_response = await _decide(db_client, second)

    assert first_response.status_code == 201
    assert first_response.json()["deployment"]["status"] == "queued"
    assert second_response.status_code == 409
    assert second_response.json()["error"]["code"] == "environment_busy"
    assert len(_dispatch_jobs(db, world.deployment)) == 1
    _assert_untouched(db, second)


async def test_min_approvals_of_two_needs_two_reviewers_and_one_job(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db, min_approvals=2)
    _sign_in_as(db_client, db, world, Role.REVIEWER)

    first = await _decide(db_client, world.deployment)

    assert first.status_code == 201
    assert first.json()["deployment"]["status"] == "awaiting_approval"
    _assert_untouched(db, world.deployment, decisions=1)

    _sign_in_as(db_client, db, world, Role.REVIEWER)
    second = await _decide(db_client, world.deployment)

    assert second.status_code == 201
    assert second.json()["deployment"]["status"] == "queued"
    assert len(_decisions(db, world.deployment)) == 2
    assert len(_dispatch_jobs(db, world.deployment)) == 1
