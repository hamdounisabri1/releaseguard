"""The history filters of ``GET /deployments`` (SCRUM-100): environment type, requester and a
half-open date range on ``created_at``, plus the requester's name on each item.
"""

import uuid
from datetime import UTC, datetime

from httpx import AsyncClient
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import User, Workspace
from tests.factories import make_deployment, make_workspace
from tests.test_deployments_read import URL, E, S, _as, _setup

JAN = datetime(2026, 1, 1, tzinfo=UTC)
FEB = datetime(2026, 2, 1, tzinfo=UTC)
MAR = datetime(2026, 3, 1, tzinfo=UTC)


def _history(db: Session, workspace: Workspace, requester: uuid.UUID) -> tuple[str, str]:
    """A January staging request by `requester` and a February production one by the policy."""
    _, envs, release = _setup(db, workspace)
    january = make_deployment(db, release, envs[E.STAGING], S.SUCCEEDED)
    january.requested_by, january.created_at = requester, JAN
    february = make_deployment(db, release, envs[E.PRODUCTION], S.FAILED)
    february.requested_by, february.created_at = None, FEB
    db.flush()
    return str(january.id), str(february.id)


async def _ids(client: AsyncClient, params: dict[str, str]) -> list[str]:
    response = await client.get(URL, params=params)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


async def test_filters_environment_requester_and_range(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    viewer = _as(db_client, db, workspace, Role.VIEWER)
    january, february = _history(db, workspace, viewer)

    assert await _ids(db_client, {"environment_type": "production"}) == [february]
    assert await _ids(db_client, {"actor": str(viewer)}) == [january]
    # `from` is included, `to` is not.
    assert await _ids(db_client, {"from": FEB.isoformat()}) == [february]
    assert await _ids(db_client, {"to": FEB.isoformat()}) == [january]
    both = {"from": JAN.isoformat(), "to": MAR.isoformat()}
    assert await _ids(db_client, both) == [february, january]

    items = (await db_client.get(URL)).json()["items"]
    requester = db.get(User, viewer)
    assert requester is not None
    assert [item["requested_by_name"] for item in items] == [None, requester.display_name]


async def test_another_workspaces_requester_or_application_matches_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    other = make_workspace(db)
    stranger = _as(db_client, db, other, Role.VIEWER)
    theirs, _ = _history(db, other, stranger)
    their_item = (await db_client.get(f"{URL}/{theirs}")).json()
    workspace = make_workspace(db)
    viewer = _as(db_client, db, workspace, Role.VIEWER)
    _history(db, workspace, viewer)

    assert await _ids(db_client, {"actor": str(stranger)}) == []
    assert await _ids(db_client, {"application_id": their_item["application_id"]}) == []


async def test_invalid_filters_are_422(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    _as(db_client, db, workspace, Role.VIEWER)

    for params in (
        {"status": "nope"},
        {"environment_type": "nope"},
        {"actor": "nope"},
        {"from": "2026-01-01T00:00:00"},
        {"to": "nope"},
    ):
        response = await db_client.get(URL, params=params)
        assert response.status_code == 422, params

    for end in (JAN, FEB):
        response = await db_client.get(URL, params={"from": FEB.isoformat(), "to": end.isoformat()})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_date_range"
