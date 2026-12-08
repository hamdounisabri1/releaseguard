"""``GET /audit-logs`` (SCRUM-58): any member reads the workspace's audit trail, newest first,
filtered by target or actor; another workspace's entries never appear.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import AuditLog, User, Workspace
from app.services.audit import Actor, AuditTarget, record_audit
from tests.conftest import sign_in
from tests.factories import make_workspace, make_workspace_user

URL = "/api/v1/audit-logs"
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def _entry(
    db: Session,
    workspace: Workspace,
    *,
    action: str,
    minutes: int,
    actor: User | None = None,
    target_id: uuid.UUID | None = None,
    target_type: str = "deployment",
) -> AuditLog:
    entry = AuditLog(
        workspace_id=workspace.id,
        actor_id=actor.id if actor else None,
        actor_type="user" if actor else "system",
        action=action,
        target_type=target_type,
        target_id=target_id or uuid.uuid4(),
        details_json={"note": action},
        created_at=NOW + timedelta(minutes=minutes),
    )
    db.add(entry)
    db.flush()
    return entry


def _as(client: AsyncClient, db: Session, workspace: Workspace, role: Role) -> User:
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)
    return user


@pytest.mark.parametrize("role", list(Role))
async def test_every_role_reads_the_trail_newest_first_with_the_actor_name(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    workspace = make_workspace(db)
    user = _as(db_client, db, workspace, role)
    target = uuid.uuid4()
    _entry(db, workspace, action="deployment.requested", minutes=0, actor=user, target_id=target)
    _entry(db, workspace, action="deployment.approved", minutes=1, actor=user, target_id=target)
    _entry(db, workspace, action="deployment.dispatched", minutes=2, target_id=target)

    response = await db_client.get(URL)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["total"], body["page"], body["page_size"]) == (3, 1, 50)
    assert [item["action"] for item in body["items"]] == [
        "deployment.dispatched",
        "deployment.approved",
        "deployment.requested",
    ]
    system, approved, _ = body["items"]
    assert (system["actor_type"], system["actor_id"], system["actor_name"]) == (
        "system",
        None,
        None,
    )
    assert approved["actor_id"] == str(user.id)
    assert approved["actor_name"] == user.display_name
    assert (approved["target_type"], approved["target_id"]) == ("deployment", str(target))
    assert approved["details"] == {"note": "deployment.approved"}


async def test_the_trail_filters_by_target_and_by_actor(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    user = _as(db_client, db, workspace, Role.VIEWER)
    other = make_workspace_user(db, workspace, Role.ADMIN)
    target = uuid.uuid4()
    _entry(db, workspace, action="deployment.requested", minutes=0, actor=user, target_id=target)
    _entry(db, workspace, action="deployment.approved", minutes=1, actor=other, target_id=target)
    _entry(
        db,
        workspace,
        action="application.created",
        minutes=2,
        actor=other,
        target_type="application",
    )

    by_target = await db_client.get(
        URL, params={"target_type": "deployment", "target_id": str(target)}
    )
    by_actor = await db_client.get(URL, params={"actor": str(other.id)})
    by_type = await db_client.get(URL, params={"target_type": "application"})

    assert [i["action"] for i in by_target.json()["items"]] == [
        "deployment.approved",
        "deployment.requested",
    ]
    assert [i["action"] for i in by_actor.json()["items"]] == [
        "application.created",
        "deployment.approved",
    ]
    assert [i["action"] for i in by_type.json()["items"]] == ["application.created"]


async def test_the_trail_is_paginated(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, Role.VIEWER)
    for minute in range(3):
        _entry(db, workspace, action=f"deployment.step{minute}", minutes=minute)

    response = await db_client.get(URL, params={"page": 2, "page_size": 2})

    body = response.json()
    assert (body["total"], body["page"], body["page_size"]) == (3, 2, 2)
    assert [i["action"] for i in body["items"]] == ["deployment.step0"]


async def test_another_workspaces_entries_never_appear(db_client: AsyncClient, db: Session) -> None:
    mine = make_workspace(db)
    theirs = make_workspace(db)
    _as(db_client, db, mine, Role.ADMIN)
    stranger = make_workspace_user(db, theirs, Role.ADMIN)
    target = uuid.uuid4()
    _entry(db, theirs, action="deployment.requested", minutes=0, actor=stranger, target_id=target)
    _entry(db, mine, action="deployment.requested", minutes=1)

    everything = await db_client.get(URL)
    by_their_target = await db_client.get(URL, params={"target_id": str(target)})
    by_their_actor = await db_client.get(URL, params={"actor": str(stranger.id)})

    assert everything.json()["total"] == 1
    for response in (by_their_target, by_their_actor):
        assert response.status_code == 200
        assert response.json()["items"] == []
        assert response.json()["total"] == 0


async def test_the_trail_needs_a_session(db_client: AsyncClient) -> None:
    response = await db_client.get(URL)

    assert response.status_code == 401


@pytest.mark.parametrize(
    "params",
    [
        {"target_id": "not-a-uuid"},
        {"actor": "not-a-uuid"},
        {"page_size": 101},
        {"page_size": 0},
        {"page": 0},
        {"target_type": "x" * 51},
    ],
)
async def test_bad_filters_are_422(
    db_client: AsyncClient, db: Session, params: dict[str, str | int]
) -> None:
    _as(db_client, db, make_workspace(db), Role.VIEWER)

    response = await db_client.get(URL, params=params)

    assert response.status_code == 422


async def test_entries_of_one_transaction_keep_their_order(
    db_client: AsyncClient, db: Session
) -> None:
    """A decision and the approval it causes are written in one transaction, whose ``now()`` they
    would share: ``record_audit`` stamps ``clock_timestamp()`` so newest first still holds."""
    workspace = make_workspace(db)
    _as(db_client, db, workspace, Role.VIEWER)
    target = AuditTarget("deployment", uuid.uuid4())
    actions = [f"deployment.step_{n}" for n in range(8)]
    for action in actions:
        record_audit(db, Actor.system(workspace.id), action, target)

    response = await db_client.get(URL, params={"target_id": str(target.id)})

    assert response.status_code == 200
    assert [item["action"] for item in response.json()["items"]] == actions[::-1]
