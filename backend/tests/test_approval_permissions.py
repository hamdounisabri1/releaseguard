"""Who may decide on an approval request, and the self-approval rule (SCRUM-64). Each refusal
leaves no decision row, the status unchanged and every table count as it was.
"""

from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import ApprovalDecision, Deployment, Job, User, Workspace
from app.models.enums import EnvironmentType
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import (
    make_application,
    make_approval_request,
    make_release,
    make_standard_environments,
    make_workspace,
    make_workspace_user,
)
from tests.snapshots import table_counts

ORIGIN = {"Origin": SITE_ORIGIN}


def _request(
    db: Session, *, requester_role: Role = Role.DEVELOPER
) -> tuple[Workspace, User, Deployment]:
    application = make_application(db, make_workspace(db))
    environments = make_standard_environments(db, application)
    workspace = db.get(Workspace, application.workspace_id)
    assert workspace is not None
    requester = make_workspace_user(db, workspace, requester_role)
    deployment = make_approval_request(
        db,
        make_release(db, application),
        environments[EnvironmentType.PRODUCTION],
        requested_by=requester,
    )
    return workspace, requester, deployment


async def _decide(client: AsyncClient, deployment: Deployment, decision: str = "approve") -> Any:
    return await client.post(
        f"/api/v1/deployments/{deployment.id}/decisions",
        json={"decision": decision},
        headers=ORIGIN,
    )


def _decision_count(db: Session, deployment: Deployment) -> int:
    return len(
        list(
            db.scalars(
                select(ApprovalDecision).where(ApprovalDecision.deployment_id == deployment.id)
            )
        )
    )


def _assert_untouched(db: Session, deployment: Deployment, before: dict[str, int]) -> None:
    db.refresh(deployment)
    assert deployment.status == "awaiting_approval"
    assert _decision_count(db, deployment) == 0
    assert table_counts(db) == before


async def test_developer_cannot_approve(db_client: AsyncClient, db: Session) -> None:
    workspace, _, deployment = _request(db)
    developer = make_workspace_user(db, workspace, Role.DEVELOPER)
    sign_in(db_client, db, developer.id, workspace.id)
    before = table_counts(db)

    response = await _decide(db_client, deployment)

    assert response.status_code == 403
    _assert_untouched(db, deployment, before)


async def test_viewer_cannot_approve(db_client: AsyncClient, db: Session) -> None:
    workspace, _, deployment = _request(db)
    viewer = make_workspace_user(db, workspace, Role.VIEWER)
    sign_in(db_client, db, viewer.id, workspace.id)
    before = table_counts(db)

    response = await _decide(db_client, deployment)

    assert response.status_code == 403
    _assert_untouched(db, deployment, before)


async def test_reviewer_from_other_workspace_cannot_approve(
    db_client: AsyncClient, db: Session
) -> None:
    _, _, deployment = _request(db)
    other = make_workspace(db)
    stranger = make_workspace_user(db, other, Role.REVIEWER)
    sign_in(db_client, db, stranger.id, other.id)
    before = table_counts(db)

    response = await _decide(db_client, deployment)

    assert response.status_code == 404
    _assert_untouched(db, deployment, before)
    inbox = await db_client.get("/api/v1/approvals?status=pending")
    assert inbox.status_code == 200
    assert str(deployment.id) not in [i["deployment_id"] for i in inbox.json()["items"]]


async def test_self_approval_blocked_when_enabled(db_client: AsyncClient, db: Session) -> None:
    workspace, admin, deployment = _request(db, requester_role=Role.ADMIN)
    workspace.settings = {"block_self_approval": True}
    db.flush()
    sign_in(db_client, db, admin.id, workspace.id)
    before = table_counts(db)

    response = await _decide(db_client, deployment)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "self_approval_blocked"
    _assert_untouched(db, deployment, before)


async def test_self_approval_allowed_when_disabled(db_client: AsyncClient, db: Session) -> None:
    workspace, admin, deployment = _request(db, requester_role=Role.ADMIN)
    workspace.settings = {"block_self_approval": False}
    db.flush()
    sign_in(db_client, db, admin.id, workspace.id)

    response = await _decide(db_client, deployment)

    assert response.status_code == 201, response.text
    db.refresh(deployment)
    assert deployment.status == "queued"
    assert _decision_count(db, deployment) == 1
    jobs = db.scalars(
        select(Job).where(Job.dedupe_key == f"deployment.dispatch:{deployment.id}")
    ).all()
    assert len(jobs) == 1


async def test_requester_may_reject_own_request_when_blocked(
    db_client: AsyncClient, db: Session
) -> None:
    workspace, admin, deployment = _request(db, requester_role=Role.ADMIN)
    workspace.settings = {"block_self_approval": True}
    db.flush()
    sign_in(db_client, db, admin.id, workspace.id)

    response = await _decide(db_client, deployment, "reject")

    assert response.status_code == 201, response.text
    db.refresh(deployment)
    assert deployment.status == "rejected"


async def test_admin_who_did_not_request_may_approve(db_client: AsyncClient, db: Session) -> None:
    workspace, _, deployment = _request(db)
    workspace.settings = {"block_self_approval": True}
    admin = make_workspace_user(db, workspace, Role.ADMIN)
    db.flush()
    sign_in(db_client, db, admin.id, workspace.id)

    response = await _decide(db_client, deployment)

    assert response.status_code == 201, response.text
    db.refresh(deployment)
    assert deployment.status == "queued"
