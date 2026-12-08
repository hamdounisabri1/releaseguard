"""Workspace settings: Admin-only edits, audit entries, validation, scoping."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import AuditLog, Workspace
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import make_workspace, make_workspace_user
from tests.snapshots import table_counts

ORIGIN = {"Origin": SITE_ORIGIN}


def _as(client: AsyncClient, db: Session, role: Role) -> Workspace:
    workspace = make_workspace(db)
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)
    return workspace


def _audits(db: Session, workspace: Workspace) -> list[AuditLog]:
    return list(
        db.scalars(
            select(AuditLog).where(
                AuditLog.workspace_id == workspace.id,
                AuditLog.action == "workspace.settings_updated",
            )
        )
    )


async def _patch(client: AsyncClient, body: dict[str, Any]) -> Any:
    return await client.patch("/api/v1/workspace/settings", json=body, headers=ORIGIN)


async def test_admin_flips_block_self_approval_and_one_audit_row_records_it(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)

    response = await _patch(db_client, {"block_self_approval": True})

    assert response.status_code == 200, response.text
    assert response.json()["settings"] == {"block_self_approval": True}
    db.refresh(workspace)
    assert workspace.settings["block_self_approval"] is True
    (audit,) = _audits(db, workspace)
    assert audit.target_id == workspace.id
    assert audit.details_json == {"changes": {"block_self_approval": {"from": False, "to": True}}}


async def test_the_same_value_changes_nothing_and_writes_no_audit(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    await _patch(db_client, {"block_self_approval": True})
    before = table_counts(db)

    response = await _patch(db_client, {"block_self_approval": True})
    empty = await _patch(db_client, {})

    assert response.status_code == empty.status_code == 200
    assert table_counts(db) == before
    assert len(_audits(db, workspace)) == 1


@pytest.mark.parametrize("role", [Role.DEVELOPER, Role.REVIEWER, Role.VIEWER])
async def test_only_an_admin_changes_settings(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    workspace = _as(db_client, db, role)
    before = table_counts(db)

    response = await _patch(db_client, {"block_self_approval": True})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    db.refresh(workspace)
    assert "block_self_approval" not in workspace.settings
    assert table_counts(db) == before


@pytest.mark.parametrize(
    "body", [{"block_self_approval": None}, {"unknown_setting": True}, {"block_self_approval": "x"}]
)
async def test_a_null_or_unknown_field_is_a_422_and_writes_nothing(
    db_client: AsyncClient, db: Session, body: dict[str, Any]
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    before = table_counts(db)

    response = await _patch(db_client, body)

    assert response.status_code == 422
    assert _audits(db, workspace) == []
    assert table_counts(db) == before


async def test_a_foreign_origin_is_refused(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db, Role.ADMIN)

    response = await db_client.patch(
        "/api/v1/workspace/settings",
        json={"block_self_approval": True},
        headers={"Origin": "https://evil.example"},
    )

    assert response.status_code == 403


async def test_a_viewer_reads_the_settings_and_a_missing_key_means_false(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = _as(db_client, db, Role.VIEWER)

    response = await db_client.get("/api/v1/workspace")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == str(workspace.id)
    assert body["slug"] == workspace.slug
    assert body["settings"] == {"block_self_approval": False}


async def test_a_change_applies_to_the_callers_workspace_only(
    db_client: AsyncClient, db: Session
) -> None:
    mine = _as(db_client, db, Role.ADMIN)
    other = make_workspace(db)

    await _patch(db_client, {"block_self_approval": True})

    db.refresh(other)
    assert "block_self_approval" not in other.settings
    assert [a.workspace_id for a in _audits(db, mine)] == [mine.id]
