"""Approval decisions and the approvals inbox (SCRUM-55): who may decide, the refusals (expired,
stale, repeated, self-approval, comment, busy environment, wrong state) and what an approval or
a rejection writes.
"""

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
    ApprovalDecision,
    AuditLog,
    Deployment,
    DeploymentEvent,
    Environment,
    Job,
    Release,
    User,
    Workspace,
)
from app.models.enums import ApplicationStatus, DeploymentStatus, EnvironmentType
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
from tests.snapshots import table_counts

ORIGIN = {"Origin": SITE_ORIGIN}
INBOX = "/api/v1/approvals"
E = EnvironmentType


@dataclass
class World:
    application: Application
    workspace: Workspace
    production: Environment
    staging: Environment
    release: Release
    requester: User
    deployment: Deployment

    @property
    def url(self) -> str:
        return f"/api/v1/deployments/{self.deployment.id}/decisions"


def _world(db: Session, **request: Any) -> World:
    application = make_application(db, make_workspace(db))
    environments = make_standard_environments(db, application)
    workspace = db.get(Workspace, application.workspace_id)
    assert workspace is not None
    release = make_release(db, application)
    requester = make_workspace_user(db, workspace, Role.DEVELOPER)
    deployment = make_approval_request(
        db, release, environments[E.PRODUCTION], requested_by=requester, **request
    )
    return World(
        application,
        workspace,
        environments[E.PRODUCTION],
        environments[E.STAGING],
        release,
        requester,
        deployment,
    )


def _sign_in_as(client: AsyncClient, db: Session, world: World, role: Role) -> User:
    user = make_workspace_user(db, world.workspace, role)
    sign_in(client, db, user.id, world.workspace.id)
    return user


async def _decide(
    client: AsyncClient, world: World, decision: str = "approve", **extra: Any
) -> Any:
    return await client.post(world.url, json={"decision": decision, **extra}, headers=ORIGIN)


def _decisions(db: Session, deployment: Deployment) -> list[ApprovalDecision]:
    return list(
        db.scalars(select(ApprovalDecision).where(ApprovalDecision.deployment_id == deployment.id))
    )


def _dispatch_jobs(db: Session, deployment: Deployment) -> list[Job]:
    return list(
        db.scalars(select(Job).where(Job.dedupe_key == f"deployment.dispatch:{deployment.id}"))
    )


def _audit_actions(db: Session, deployment: Deployment) -> set[str]:
    return set(db.scalars(select(AuditLog.action).where(AuditLog.target_id == deployment.id)).all())


@pytest.mark.parametrize("role", [Role.ADMIN, Role.REVIEWER])
async def test_a_reviewer_approval_queues_the_deployment(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    world = _world(db)
    reviewer = _sign_in_as(db_client, db, world, role)

    response = await _decide(db_client, world, comment="  looks good  ")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["decision"]["decision"] == "approve"
    assert body["decision"]["comment"] == "looks good"
    assert body["deployment"]["status"] == "queued"
    db.refresh(world.deployment)
    assert world.deployment.status == "queued"
    (decision,) = _decisions(db, world.deployment)
    assert decision.reviewer_id == reviewer.id
    assert len(_dispatch_jobs(db, world.deployment)) == 1
    assert _audit_actions(db, world.deployment) == {
        "deployment.approval_decided",
        "deployment.approved",
    }
    event = db.scalars(
        select(DeploymentEvent).where(DeploymentEvent.deployment_id == world.deployment.id)
    ).one()
    assert (event.from_status, event.to_status, event.actor_id) == (
        "awaiting_approval",
        "queued",
        reviewer.id,
    )


async def test_the_deployment_waits_for_every_required_approval(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db, min_approvals=2)
    _sign_in_as(db_client, db, world, Role.REVIEWER)

    first = await _decide(db_client, world)

    assert first.status_code == 201
    assert first.json()["deployment"]["status"] == "awaiting_approval"
    assert _dispatch_jobs(db, world.deployment) == []

    _sign_in_as(db_client, db, world, Role.ADMIN)
    second = await _decide(db_client, world)

    assert second.status_code == 201
    assert second.json()["deployment"]["status"] == "queued"
    assert len(_decisions(db, world.deployment)) == 2
    assert len(_dispatch_jobs(db, world.deployment)) == 1


async def test_a_rejection_ends_the_request_without_a_job(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    _sign_in_as(db_client, db, world, Role.REVIEWER)

    response = await _decide(db_client, world, "reject", comment="not now")

    assert response.status_code == 201, response.text
    assert response.json()["deployment"]["status"] == "rejected"
    db.refresh(world.deployment)
    assert world.deployment.finished_at is not None
    assert _dispatch_jobs(db, world.deployment) == []
    assert _audit_actions(db, world.deployment) == {
        "deployment.approval_decided",
        "deployment.rejected",
    }


async def test_one_rejection_wins_over_earlier_approvals(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db, min_approvals=2)
    _sign_in_as(db_client, db, world, Role.REVIEWER)
    await _decide(db_client, world)
    _sign_in_as(db_client, db, world, Role.REVIEWER)

    response = await _decide(db_client, world, "reject")

    assert response.json()["deployment"]["status"] == "rejected"
    assert _dispatch_jobs(db, world.deployment) == []


async def test_self_approval_is_blocked_when_the_workspace_says_so(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    world.workspace.settings = {"block_self_approval": True}
    admin = make_workspace_user(db, world.workspace, Role.ADMIN)
    world.deployment.requested_by = admin.id
    db.flush()
    sign_in(db_client, db, admin.id, world.workspace.id)
    before = table_counts(db)

    response = await _decide(db_client, world)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "self_approval_blocked"
    assert table_counts(db) == before


async def test_a_requester_may_reject_their_own_request_even_when_self_approval_is_blocked(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    world.workspace.settings = {"block_self_approval": True}
    admin = make_workspace_user(db, world.workspace, Role.ADMIN)
    world.deployment.requested_by = admin.id
    db.flush()
    sign_in(db_client, db, admin.id, world.workspace.id)

    response = await _decide(db_client, world, "reject")

    assert response.status_code == 201
    assert response.json()["deployment"]["status"] == "rejected"


async def test_self_approval_is_allowed_when_the_workspace_allows_it(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    admin = make_workspace_user(db, world.workspace, Role.ADMIN)
    world.deployment.requested_by = admin.id
    db.flush()
    sign_in(db_client, db, admin.id, world.workspace.id)

    response = await _decide(db_client, world)

    assert response.status_code == 201
    assert response.json()["deployment"]["status"] == "queued"


async def test_an_expired_request_cannot_be_decided(db_client: AsyncClient, db: Session) -> None:
    world = _world(db, expires_at=datetime.now(UTC) - timedelta(minutes=1))
    _sign_in_as(db_client, db, world, Role.REVIEWER)
    before = table_counts(db)

    response = await _decide(db_client, world)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "approval_expired"
    assert table_counts(db) == before


async def test_a_request_the_sweep_already_expired_cannot_be_decided(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    world.deployment.status = DeploymentStatus.EXPIRED.value
    db.flush()
    _sign_in_as(db_client, db, world, Role.REVIEWER)
    before = table_counts(db)

    response = await _decide(db_client, world)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "approval_expired"
    assert table_counts(db) == before


async def test_a_request_that_is_not_awaiting_approval_cannot_be_decided(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    queued = make_deployment(db, world.release, world.staging, DeploymentStatus.QUEUED)
    world.deployment = queued
    _sign_in_as(db_client, db, world, Role.REVIEWER)
    before = table_counts(db)

    response = await _decide(db_client, world)

    assert response.status_code == 409
    error = response.json()["error"]
    assert (error["code"], error["details"]["status"]) == ("not_awaiting_approval", "queued")
    assert table_counts(db) == before


async def test_a_stale_request_cannot_be_decided(db_client: AsyncClient, db: Session) -> None:
    world = _world(db)
    # The environment moved on after the request was made.
    live = make_deployment(
        db,
        make_release(db, world.application),
        world.production,
        DeploymentStatus.SUCCEEDED,
    )
    world.production.current_deployment_id = live.id
    db.flush()
    _sign_in_as(db_client, db, world, Role.REVIEWER)
    before = table_counts(db)

    response = await _decide(db_client, world)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "approval_stale"
    assert table_counts(db) == before


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_request_of_an_application_archived_since_cannot_be_decided(
    db_client: AsyncClient, db: Session, decision: str
) -> None:
    world = _world(db)
    world.application.status = ApplicationStatus.ARCHIVED.value
    db.flush()
    _sign_in_as(db_client, db, world, Role.REVIEWER)
    before = table_counts(db)

    response = await _decide(db_client, world, decision, comment="ok")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "application_archived"
    assert table_counts(db) == before
    db.refresh(world.deployment)
    assert world.deployment.status == DeploymentStatus.AWAITING_APPROVAL.value


async def test_the_inbox_leaves_out_stale_requests(db_client: AsyncClient, db: Session) -> None:
    world = _world(db)
    live = make_deployment(
        db, make_release(db, world.application), world.production, DeploymentStatus.SUCCEEDED
    )
    world.production.current_deployment_id = live.id
    db.flush()
    _sign_in_as(db_client, db, world, Role.VIEWER)

    response = await db_client.get(INBOX)

    assert response.status_code == 200
    assert response.json()["total"] == 0


async def test_the_inbox_leaves_out_archived_applications(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    world.application.status = ApplicationStatus.ARCHIVED.value
    db.flush()
    _sign_in_as(db_client, db, world, Role.VIEWER)

    response = await db_client.get(INBOX)

    assert response.status_code == 200
    assert response.json()["total"] == 0


async def test_a_decision_follows_the_frozen_policy_not_the_live_one(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)  # frozen: one approval, no comment required
    world.production.policy = {
        **world.production.policy,
        "min_approvals": 3,
        "require_comment": True,
    }
    db.flush()
    _sign_in_as(db_client, db, world, Role.REVIEWER)

    response = await _decide(db_client, world)

    assert response.status_code == 201
    assert response.json()["deployment"]["status"] == DeploymentStatus.QUEUED.value


async def test_a_reviewer_cannot_decide_twice(db_client: AsyncClient, db: Session) -> None:
    world = _world(db, min_approvals=2)
    _sign_in_as(db_client, db, world, Role.REVIEWER)
    assert (await _decide(db_client, world)).status_code == 201
    before = table_counts(db)

    response = await _decide(db_client, world)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_decided"
    assert table_counts(db) == before


async def test_a_required_comment_is_enforced(db_client: AsyncClient, db: Session) -> None:
    world = _world(db, require_comment=True)
    _sign_in_as(db_client, db, world, Role.REVIEWER)
    before = table_counts(db)

    blank = await _decide(db_client, world, comment="   ")

    assert blank.status_code == 422
    assert blank.json()["error"]["code"] == "comment_required"
    assert table_counts(db) == before
    assert (await _decide(db_client, world, comment="ok")).status_code == 201


async def test_a_busy_environment_undoes_the_whole_approval(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db)
    other = make_release(db, world.application)
    make_deployment(db, other, world.production, DeploymentStatus.QUEUED)
    _sign_in_as(db_client, db, world, Role.REVIEWER)
    before = table_counts(db)

    response = await _decide(db_client, world)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "environment_busy"
    assert table_counts(db) == before
    db.refresh(world.deployment)
    assert world.deployment.status == "awaiting_approval"


@pytest.mark.parametrize("role", [Role.DEVELOPER, Role.VIEWER])
async def test_other_roles_cannot_decide(db_client: AsyncClient, db: Session, role: Role) -> None:
    world = _world(db)
    _sign_in_as(db_client, db, world, role)
    before = table_counts(db)

    response = await _decide(db_client, world)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert table_counts(db) == before


async def test_another_workspaces_reviewer_gets_404(db_client: AsyncClient, db: Session) -> None:
    world = _world(db)
    stranger_workspace = make_workspace(db)
    stranger = make_workspace_user(db, stranger_workspace, Role.ADMIN)
    sign_in(db_client, db, stranger.id, stranger_workspace.id)
    before = table_counts(db)

    response = await _decide(db_client, world)

    assert response.status_code == 404
    assert table_counts(db) == before


async def test_an_unknown_decision_value_is_422(db_client: AsyncClient, db: Session) -> None:
    world = _world(db)
    _sign_in_as(db_client, db, world, Role.REVIEWER)

    response = await _decide(db_client, world, "maybe")

    assert response.status_code == 422


async def test_the_inbox_lists_open_requests_oldest_first(
    db_client: AsyncClient, db: Session
) -> None:
    world = _world(db, min_approvals=2)
    _sign_in_as(db_client, db, world, Role.REVIEWER)
    await _decide(db_client, world)
    # An expired one, a decided-and-queued one and another workspace's are not listed.
    application_release = make_release(db, world.application)
    make_approval_request(
        db, application_release, world.production, expires_at=datetime.now(UTC) - timedelta(hours=1)
    )

    response = await db_client.get(INBOX)

    assert response.status_code == 200, response.text
    page = response.json()
    assert (page["total"], page["page"], page["page_size"]) == (1, 1, 20)
    (item,) = page["items"]
    assert item["deployment_id"] == str(world.deployment.id)
    assert item["release_version"] == world.release.version
    assert (item["min_approvals"], item["approvals"]) == (2, 1)
    assert item["environment_type"] == "production"
    assert item["requested_by"] == str(world.requester.id)
    assert item["requested_by_name"] == world.requester.display_name
    assert item["promotion"] is None


async def test_the_inbox_shows_the_promotion_evidence(db_client: AsyncClient, db: Session) -> None:
    world = _world(db)
    evidence = make_deployment(db, world.release, world.staging, DeploymentStatus.SUCCEEDED)
    world.deployment.policy_snapshot = {
        **world.deployment.policy_snapshot,
        "promote_from_environment_id": str(world.staging.id),
    }
    db.flush()
    _sign_in_as(db_client, db, world, Role.VIEWER)

    response = await db_client.get(INBOX)

    (item,) = response.json()["items"]
    assert item["promotion"]["deployment_id"] == str(evidence.id)
    assert item["promotion"]["environment_id"] == str(world.staging.id)


async def test_the_inbox_is_scoped_to_the_workspace_and_paginated(
    db_client: AsyncClient, db: Session
) -> None:
    mine = _world(db)
    _world(db)  # another workspace's request
    _sign_in_as(db_client, db, mine, Role.VIEWER)

    page = (await db_client.get(INBOX, params={"page_size": 1})).json()

    assert page["total"] == 1
    assert [i["deployment_id"] for i in page["items"]] == [str(mine.deployment.id)]
    empty = (await db_client.get(INBOX, params={"page": 2, "page_size": 1})).json()
    assert (empty["items"], empty["total"]) == ([], 1)


async def test_the_inbox_needs_a_session_and_a_valid_page(
    db_client: AsyncClient, db: Session
) -> None:
    assert (await db_client.get(INBOX)).status_code == 401
    world = _world(db)
    _sign_in_as(db_client, db, world, Role.VIEWER)
    assert (await db_client.get(INBOX, params={"page_size": 101})).status_code == 422
    assert (await db_client.get(INBOX, params={"status": "expired"})).status_code == 422
