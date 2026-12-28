"""``/workspace/members``: list, change a role, remove (SCRUM-146)."""

import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import ForbiddenError
from app.core.permissions import Role
from app.models import AuditLog, User, UserSession, Workspace, WorkspaceMember
from app.repositories import members as member_repository
from app.services import member_service
from app.services.auth_service import Principal
from tests.conftest import SITE_ORIGIN, client_for, sign_in
from tests.factories import make_member, make_user, make_workspace, make_workspace_user
from tests.snapshots import table_counts

ORIGIN = {"Origin": SITE_ORIGIN}
MEMBERS = "/api/v1/workspace/members"


def _as(client: AsyncClient, db: Session, workspace: Workspace, role: Role) -> User:
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)
    return user


def _role(db: Session, workspace: Workspace, user: User) -> str | None:
    """The stored role, read from the database (not the session's identity map)."""
    return db.scalar(
        select(WorkspaceMember.role).where(
            WorkspaceMember.workspace_id == workspace.id, WorkspaceMember.user_id == user.id
        )
    )


def _audits(db: Session, workspace: Workspace, action: str) -> list[AuditLog]:
    return list(
        db.scalars(
            select(AuditLog).where(AuditLog.workspace_id == workspace.id, AuditLog.action == action)
        )
    )


async def _patch(client: AsyncClient, user_id: uuid.UUID, body: dict[str, Any]) -> Response:
    return await client.patch(f"{MEMBERS}/{user_id}", json=body, headers=ORIGIN)


async def _delete(client: AsyncClient, user_id: uuid.UUID) -> Response:
    return await client.delete(f"{MEMBERS}/{user_id}", headers=ORIGIN)


async def test_the_list_holds_only_this_workspaces_members_oldest_first(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    admin = make_user(db, email=f"admin-{uuid.uuid4()}@example.com")
    developer = make_user(db)
    viewer = make_user(db)
    # joined_at defaults to now(), which is the same for every row of one test transaction.
    for user, role, day in ((viewer, Role.VIEWER, 3), (admin, Role.ADMIN, 1)):
        make_member(db, workspace, user, role).joined_at = datetime(2026, 1, day, tzinfo=UTC)
    make_member(db, workspace, developer, Role.DEVELOPER).joined_at = datetime(
        2026, 1, 2, tzinfo=UTC
    )
    make_workspace_user(db, make_workspace(db), Role.ADMIN)
    db.flush()
    sign_in(db_client, db, admin.id, workspace.id)

    first = await db_client.get(MEMBERS, params={"page_size": 2})
    second = await db_client.get(MEMBERS, params={"page_size": 2, "page": 2})

    assert first.status_code == 200
    assert (first.json()["total"], first.json()["page"], first.json()["page_size"]) == (3, 1, 2)
    listed = first.json()["items"] + second.json()["items"]
    assert [item["id"] for item in listed] == [str(admin.id), str(developer.id), str(viewer.id)]
    assert listed[0] == {
        "id": str(admin.id),
        "email": admin.email,
        "display_name": admin.display_name,
        "role": "admin",
        "joined_at": listed[0]["joined_at"],
    }
    assert datetime.fromisoformat(listed[0]["joined_at"]) == datetime(2026, 1, 1, tzinfo=UTC)


async def test_a_role_change_applies_to_the_members_next_request(
    db_app: FastAPI, db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    admin = _as(db_client, db, workspace, Role.ADMIN)
    async with client_for(db_app) as other_client:
        other = _as(other_client, db, workspace, Role.ADMIN)
        assert (await other_client.get(MEMBERS)).status_code == 200

        response = await _patch(db_client, other.id, {"role": "viewer"})

        assert response.status_code == 200
        assert response.json()["role"] == "viewer"
        refused = await other_client.get(MEMBERS)  # the same cookie
        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == "forbidden"

    assert _role(db, workspace, other) == "viewer"
    [entry] = _audits(db, workspace, "member.role_changed")
    assert (entry.actor_id, entry.target_type, entry.target_id) == (admin.id, "user", other.id)
    assert entry.details_json == {"changes": {"role": {"from": "admin", "to": "viewer"}}}


async def test_sending_the_current_role_changes_nothing_and_writes_no_audit(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    admin = _as(db_client, db, workspace, Role.ADMIN)
    before = table_counts(db)

    # Even for the only Admin: nothing is taken away.
    response = await _patch(db_client, admin.id, {"role": "admin"})

    assert response.status_code == 200
    assert response.json()["role"] == "admin"
    assert table_counts(db) == before


async def test_removal_ends_their_sessions_and_keeps_their_name_in_the_audit_log(
    db_app: FastAPI, db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    admin = _as(db_client, db, workspace, Role.ADMIN)
    async with client_for(db_app) as other_client:
        other = _as(other_client, db, workspace, Role.ADMIN)
        other.display_name = "Bea Builder"
        db.flush()
        changed = await other_client.patch(
            "/api/v1/workspace/settings", json={"block_self_approval": True}, headers=ORIGIN
        )
        assert changed.status_code == 200

        response = await _delete(db_client, other.id)

        assert response.status_code == 204
        assert response.content == b""
        assert (await other_client.get("/api/v1/auth/me")).status_code == 401

    assert _role(db, workspace, other) is None
    sessions = select(func.count()).select_from(UserSession).where(UserSession.user_id == other.id)
    assert db.scalar(sessions) == 0
    assert db.scalar(select(User.id).where(User.id == other.id)) == other.id
    log = await db_client.get("/api/v1/audit-logs", params={"actor": str(other.id)})
    assert [(e["action"], e["actor_name"]) for e in log.json()["items"]] == [
        ("workspace.settings_updated", "Bea Builder")
    ]
    [entry] = _audits(db, workspace, "member.removed")
    assert (entry.actor_id, entry.target_type, entry.target_id) == (admin.id, "user", other.id)
    assert entry.details_json == {"role": "admin"}


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
async def test_the_last_admin_cannot_be_demoted_or_removed_even_by_themselves(
    db_client: AsyncClient, db: Session, method: str
) -> None:
    workspace = make_workspace(db)
    admin = _as(db_client, db, workspace, Role.ADMIN)
    make_workspace_user(db, workspace, Role.DEVELOPER)
    make_workspace_user(db, make_workspace(db), Role.ADMIN)  # another workspace's doesn't count
    before = table_counts(db)

    if method == "PATCH":
        response = await _patch(db_client, admin.id, {"role": "developer"})
    else:
        response = await _delete(db_client, admin.id)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "last_admin"
    assert _role(db, workspace, admin) == "admin"
    assert table_counts(db) == before
    assert (await db_client.get(MEMBERS)).status_code == 200  # still signed in


@pytest.mark.parametrize("disabled", ["user", "membership"])
async def test_a_disabled_admin_does_not_count_and_can_still_be_removed(
    db_client: AsyncClient, db: Session, disabled: str
) -> None:
    workspace = make_workspace(db)
    admin = _as(db_client, db, workspace, Role.ADMIN)
    other = make_user(db, status="disabled" if disabled == "user" else "active")
    membership = make_member(db, workspace, other, Role.ADMIN)
    if disabled == "membership":
        membership.membership_status = "disabled"
        db.flush()

    refused = await _patch(db_client, admin.id, {"role": "viewer"})
    removed = await _delete(db_client, other.id)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "last_admin"
    assert removed.status_code == 204
    assert _role(db, workspace, admin) == "admin"


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
async def test_an_admin_may_step_down_while_another_admin_remains(
    db_client: AsyncClient, db: Session, method: str
) -> None:
    workspace = make_workspace(db)
    admin = _as(db_client, db, workspace, Role.ADMIN)
    make_workspace_user(db, workspace, Role.ADMIN)

    if method == "PATCH":
        response = await _patch(db_client, admin.id, {"role": "reviewer"})
        assert response.status_code == 200
        expected, next_status = "reviewer", 403
    else:
        response = await _delete(db_client, admin.id)
        assert response.status_code == 204
        expected, next_status = None, 401

    assert _role(db, workspace, admin) == expected
    assert (await db_client.get(MEMBERS)).status_code == next_status


@pytest.mark.parametrize("role", [Role.DEVELOPER, Role.REVIEWER, Role.VIEWER])
async def test_only_an_admin_manages_members(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, role)
    admin = make_workspace_user(db, workspace, Role.ADMIN)
    make_workspace_user(db, workspace, Role.ADMIN)
    before = table_counts(db)

    responses = [
        await db_client.get(MEMBERS),
        await _patch(db_client, admin.id, {"role": "viewer"}),
        await _delete(db_client, admin.id),
    ]

    assert [(r.status_code, r.json()["error"]["code"]) for r in responses] == [
        (403, "forbidden")
    ] * 3
    assert _role(db, workspace, admin) == "admin"
    assert table_counts(db) == before


async def test_another_workspaces_member_is_404_and_untouched(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, Role.ADMIN)
    elsewhere = make_workspace(db)
    stranger = make_workspace_user(db, elsewhere, Role.DEVELOPER)
    before = table_counts(db)

    for user_id in (stranger.id, uuid.uuid4()):
        for response in (
            await _patch(db_client, user_id, {"role": "viewer"}),
            await _delete(db_client, user_id),
        ):
            assert response.status_code == 404
            assert response.json()["error"]["code"] == "not_found"

    assert _role(db, elsewhere, stranger) == "developer"
    assert table_counts(db) == before


@pytest.mark.parametrize(
    "body",
    [{"role": "owner"}, {"role": None}, {}, {"role": "viewer", "email": "x@example.com"}],
    ids=["unknown-role", "null-role", "no-role", "extra-field"],
)
async def test_an_unknown_role_or_field_is_422(
    db_client: AsyncClient, db: Session, body: dict[str, Any]
) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, Role.ADMIN)
    member = make_workspace_user(db, workspace, Role.DEVELOPER)
    before = table_counts(db)

    response = await _patch(db_client, member.id, body)

    assert response.status_code == 422
    assert _role(db, workspace, member) == "developer"
    assert table_counts(db) == before


@pytest.fixture
def committed_admins(
    engine: Engine,
) -> Iterator[tuple[sessionmaker[Session], uuid.UUID, uuid.UUID, uuid.UUID]]:
    """A really committed workspace with two Admins (two connections must see it), and its
    cleanup.
    """
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as db:
        workspace = make_workspace(db)
        first = make_workspace_user(db, workspace, Role.ADMIN)
        second = make_workspace_user(db, workspace, Role.ADMIN)
        workspace_id, first_id, second_id = workspace.id, first.id, second.id
        db.commit()
    try:
        yield factory, workspace_id, first_id, second_id
    finally:
        with factory() as db:
            db.execute(delete(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace_id))
            db.execute(delete(User).where(User.id.in_([first_id, second_id])))
            db.execute(delete(Workspace).where(Workspace.id == workspace_id))
            db.commit()


@pytest.mark.parametrize(
    "refused",
    [
        lambda db, principal: member_service.update_role(
            db, principal, principal.user_id, Role.VIEWER
        ),
        lambda db, principal: member_service.remove_member(db, principal, principal.user_id),
    ],
    ids=["demote", "remove"],
)
def test_two_admins_cannot_take_each_others_role_at_once(
    committed_admins: tuple[sessionmaker[Session], uuid.UUID, uuid.UUID, uuid.UUID],
    refused: Callable[[Session, Principal], object],
) -> None:
    factory, workspace_id, first_id, second_id = committed_admins
    other = factory()
    member_repository.lock_workspace(other, workspace_id)
    row = member_repository.get(other, workspace_id, second_id)
    assert row is not None
    row[0].role = Role.VIEWER.value
    other.flush()
    # The other demotion still holds the lock when this one starts: it waits, then counts again.
    timer = threading.Timer(0.3, other.commit)
    timer.start()

    principal = Principal(
        user_id=first_id, workspace_id=workspace_id, role=Role.ADMIN, session_id=uuid.uuid4()
    )
    try:
        with factory() as db, pytest.raises(member_service.LastAdminError):
            refused(db, principal)
    finally:
        timer.join()
        other.close()

    with factory() as db:
        assert member_repository.count_active_admins(db, workspace_id) == 1


@pytest.mark.parametrize(
    "refused",
    [
        lambda db, me, _other: member_service.update_role(db, me, me.user_id, Role.ADMIN),
        lambda db, me, other: member_service.update_role(db, me, other, Role.VIEWER),
        lambda db, me, other: member_service.remove_member(db, me, other),
    ],
    ids=["takes the role back", "demotes the other", "removes the other"],
)
def test_an_admin_demoted_while_their_request_waits_changes_nothing(
    committed_admins: tuple[sessionmaker[Session], uuid.UUID, uuid.UUID, uuid.UUID],
    refused: Callable[[Session, Principal, uuid.UUID], object],
) -> None:
    factory, workspace_id, first_id, second_id = committed_admins
    other = factory()
    member_repository.lock_workspace(other, workspace_id)
    row = member_repository.get(other, workspace_id, first_id)
    assert row is not None
    row[0].role = Role.VIEWER.value
    other.flush()
    timer = threading.Timer(0.3, other.commit)
    timer.start()

    # Authenticated as an Admin before the demotion was committed.
    principal = Principal(
        user_id=first_id, workspace_id=workspace_id, role=Role.ADMIN, session_id=uuid.uuid4()
    )
    try:
        with factory() as db, pytest.raises(ForbiddenError):
            refused(db, principal, second_id)
    finally:
        timer.join()
        other.close()

    with factory() as db:
        roles = dict(
            db.execute(
                select(WorkspaceMember.user_id, WorkspaceMember.role).where(
                    WorkspaceMember.workspace_id == workspace_id
                )
            ).all()
        )
    assert roles == {first_id: Role.VIEWER.value, second_id: Role.ADMIN.value}
