"""Environment read and update: Admin-only edits, policy validation, cross-workspace 404."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import AuditLog, Environment, Workspace
from app.models.enums import HealthStatus
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import make_workspace, make_workspace_user
from tests.snapshots import table_counts

ORIGIN = {"Origin": SITE_ORIGIN}


def _as(
    client: AsyncClient, db: Session, role: Role, workspace: Workspace | None = None
) -> Workspace:
    workspace = workspace or make_workspace(db)
    user = make_workspace_user(db, workspace, role)
    sign_in(client, db, user.id, workspace.id)
    return workspace


async def _environments(client: AsyncClient) -> list[dict[str, Any]]:
    """Create an application and return its three environments (dev, staging, prod)."""
    created = await client.post(
        "/api/v1/applications",
        json={
            "name": "TaskFlow",
            "repository_owner": "octo",
            "repository_name": f"r-{uuid.uuid4().hex[:6]}",
        },
        headers=ORIGIN,
    )
    assert created.status_code == 201, created.text
    response = await client.get(f"/api/v1/applications/{created.json()['id']}/environments")
    environments: list[dict[str, Any]] = response.json()
    return environments


async def _patch(client: AsyncClient, environment_id: str, body: dict[str, Any]) -> Any:
    return await client.patch(f"/api/v1/environments/{environment_id}", json=body, headers=ORIGIN)


async def test_admin_updates_timing_and_merges_policy_fields(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)
    _, _, prod = await _environments(db_client)

    response = await _patch(
        db_client,
        prod["id"],
        {"failure_threshold": 5, "policy": {"min_approvals": 2, "require_comment": True}},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["failure_threshold"] == 5
    assert body["policy"]["min_approvals"] == 2
    assert body["policy"]["require_comment"] is True
    assert body["policy"]["requires_approval"] is True  # untouched fields keep their value
    assert (
        body["policy"]["promote_from_environment_id"]
        == prod["policy"]["promote_from_environment_id"]
    )
    (entry,) = db.scalars(select(AuditLog).where(AuditLog.action == "environment.updated")).all()
    assert entry.target_id == uuid.UUID(prod["id"])
    assert entry.details_json["changes"] == {
        "failure_threshold": {"from": 3, "to": 5},
        "policy": {
            "min_approvals": {"from": 1, "to": 2},
            "require_comment": {"from": False, "to": True},
        },
    }
    fetched = (await db_client.get(f"/api/v1/environments/{prod['id']}")).json()
    assert fetched == body


async def test_an_unchanged_update_writes_no_audit_entry(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)

    response = await _patch(db_client, dev["id"], {"failure_threshold": 3})

    assert response.status_code == 200
    assert db.scalars(select(AuditLog).where(AuditLog.action == "environment.updated")).all() == []


@pytest.mark.parametrize("role", [Role.DEVELOPER, Role.REVIEWER, Role.VIEWER])
async def test_only_admins_configure_environments(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)
    _as(db_client, db, role, workspace)

    response = await _patch(db_client, dev["id"], {"failure_threshold": 4})

    assert response.status_code == 403
    assert (await db_client.get(f"/api/v1/environments/{dev['id']}")).status_code == 200


async def test_another_workspaces_environment_is_404(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)
    _as(db_client, db, Role.ADMIN)

    assert (await db_client.get(f"/api/v1/environments/{dev['id']}")).status_code == 404
    assert (await _patch(db_client, dev["id"], {"failure_threshold": 4})).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"health_url": ""},
        {"health_url": "x" * 2049},
        {"failure_threshold": 0},
        {"failure_threshold": None},
        {"timeout_ms": 99},
        {"expected_status": 600},
        {"policy": {"min_approvals": 0}},
        {"policy": {"approval_ttl_hours": 1000}},
        {"policy": {"unknown": True}},
    ],
    ids=lambda b: str(b),
)
async def test_invalid_input_is_422(
    db_client: AsyncClient, db: Session, body: dict[str, Any]
) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)

    response = await _patch(db_client, dev["id"], body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_admin_saves_a_health_url_and_the_check_state_restarts(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)

    response = await _patch(db_client, dev["id"], {"health_url": "https://taskflow.example.com/h"})

    assert response.status_code == 200
    body = response.json()
    assert body["health_url"] == "https://taskflow.example.com/h"
    assert (body["health_status"], body["consecutive_failures"]) == ("unknown", 0)
    assert body["next_check_at"] is None
    (entry,) = db.scalars(select(AuditLog).where(AuditLog.action == "environment.updated")).all()
    assert entry.details_json["changes"] == {
        "health_url": {"from": None, "to": "https://taskflow.example.com/h"}
    }


async def test_the_audit_entry_never_stores_a_health_url_query_string(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)
    await _patch(db_client, dev["id"], {"health_url": "https://one.example.com/h?key=secret"})

    response = await _patch(
        db_client, dev["id"], {"health_url": "https://two.example.com:8443/h?key=other#frag"}
    )

    assert response.status_code == 200
    assert response.json()["health_url"] == "https://two.example.com:8443/h?key=other#frag"
    entries = db.scalars(select(AuditLog).where(AuditLog.action == "environment.updated")).all()
    # The ids are random UUIDs and the rows share one transaction time: order by the chain.
    changes = sorted(
        (e.details_json["changes"]["health_url"] for e in entries),
        key=lambda change: change["from"] is not None,
    )
    assert changes == [
        {"from": None, "to": "https://one.example.com/h"},
        {"from": "https://one.example.com/h", "to": "https://two.example.com:8443/h"},
    ]
    assert all("secret" not in str(e.details_json) for e in entries)


async def test_changing_the_health_url_resets_a_running_check(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)
    await _patch(db_client, dev["id"], {"health_url": "https://one.example.com/h"})
    environment = db.get(Environment, uuid.UUID(dev["id"]))
    assert environment is not None
    environment.health_status = HealthStatus.UNHEALTHY
    environment.consecutive_failures = 3
    environment.next_check_at = datetime(2030, 1, 1, tzinfo=UTC)
    db.commit()

    response = await _patch(db_client, dev["id"], {"health_url": "https://two.example.com/h"})

    body = response.json()
    assert (body["health_status"], body["consecutive_failures"]) == ("unknown", 0)
    assert body["next_check_at"] is None


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://169.254.169.254/", "address_not_allowed"),
        ("http://localhost:8000/healthz", "address_not_allowed"),
        ("file:///etc/passwd", "scheme_not_allowed"),
        ("https://user:hunter2@example.com/", "userinfo_not_allowed"),
    ],
)
async def test_a_blocked_health_url_is_422_and_changes_nothing(
    db_client: AsyncClient, db: Session, url: str, reason: str
) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)
    before = table_counts(db)

    response = await _patch(db_client, dev["id"], {"health_url": url})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "health_url_not_allowed"
    assert error["details"] == {"reason": reason}
    assert url not in response.text and "hunter2" not in response.text
    assert table_counts(db) == before
    assert (await db_client.get(f"/api/v1/environments/{dev['id']}")).json()["health_url"] is None


async def test_null_clears_the_health_url(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)
    await _patch(db_client, dev["id"], {"health_url": "https://taskflow.example.com/h"})

    response = await _patch(db_client, dev["id"], {"health_url": None})

    assert response.status_code == 200
    assert response.json()["health_url"] is None


async def test_a_developer_cannot_set_a_health_url(db_client: AsyncClient, db: Session) -> None:
    workspace = _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)
    _as(db_client, db, Role.DEVELOPER, workspace)

    response = await _patch(db_client, dev["id"], {"health_url": "https://taskflow.example.com/h"})

    assert response.status_code == 403
    assert (await db_client.get(f"/api/v1/environments/{dev['id']}")).json()["health_url"] is None


async def test_promote_from_must_be_a_sibling_environment(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, staging, _ = await _environments(db_client)
    other_dev, _, _ = await _environments(db_client)

    for source in (staging["id"], other_dev["id"], str(uuid.uuid4())):
        target = staging if source == staging["id"] else dev
        response = await _patch(
            db_client, target["id"], {"policy": {"promote_from_environment_id": source}}
        )
        assert response.status_code == 422, source
        assert response.json()["error"]["code"] == "invalid_policy"


async def test_promotion_cycles_are_refused(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, prod = await _environments(db_client)

    # prod <- staging <- dev already; dev <- prod would close the loop.
    response = await _patch(
        db_client, dev["id"], {"policy": {"promote_from_environment_id": prod["id"]}}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_policy"


async def test_environments_of_an_archived_application_cannot_be_edited(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)
    await db_client.post(f"/api/v1/applications/{dev['application_id']}/archive", headers=ORIGIN)

    response = await _patch(db_client, dev["id"], {"failure_threshold": 4})

    assert response.status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        {"policy": {"min_approvals": None}},
        {"policy": {"requires_approval": None}},
        {"failure_threshold": None},
        {"policy": None},
    ],
    ids=lambda b: str(b),
)
async def test_explicit_nulls_are_422_not_500(
    db_client: AsyncClient, db: Session, body: dict[str, Any]
) -> None:
    _as(db_client, db, Role.ADMIN)
    _, _, prod = await _environments(db_client)

    response = await _patch(db_client, prod["id"], body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_a_verify_window_too_short_for_the_checks_is_422_and_changes_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)  # stored: 3 successes, 5000 ms, 300 s
    before = table_counts(db)

    response = await _patch(db_client, dev["id"], {"verify_timeout_seconds": 10})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "verify_timeout_too_short"
    assert error["details"] == {"minimum": 35}  # 2 gaps of 10 s + 3 probes of up to 5 s
    assert table_counts(db) == before
    assert db.scalars(select(AuditLog).where(AuditLog.action == "environment.updated")).all() == []
    fetched = (await db_client.get(f"/api/v1/environments/{dev['id']}")).json()
    assert fetched["verify_timeout_seconds"] == 300


async def test_the_verify_window_check_merges_sent_values_with_stored_ones(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)
    assert (await _patch(db_client, dev["id"], {"verify_successes": 20})).status_code == 200

    # Only timeout_ms is sent: 19 gaps of 10 s + 20 probes of 6 s = 310 s > the stored 300 s.
    response = await _patch(db_client, dev["id"], {"timeout_ms": 6000})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "verify_timeout_too_short"
    assert response.json()["error"]["details"] == {"minimum": 310}
    # Sending the window together with it makes the combination valid.
    ok = await _patch(db_client, dev["id"], {"timeout_ms": 6000, "verify_timeout_seconds": 310})
    assert ok.status_code == 200
    assert ok.json()["verify_timeout_seconds"] == 310


async def test_a_verify_window_exactly_at_the_minimum_is_accepted(
    db_client: AsyncClient, db: Session
) -> None:
    _as(db_client, db, Role.ADMIN)
    dev, _, _ = await _environments(db_client)

    response = await _patch(db_client, dev["id"], {"verify_timeout_seconds": 35})

    assert response.status_code == 200
    assert response.json()["verify_timeout_seconds"] == 35


async def test_promote_from_can_be_cleared(db_client: AsyncClient, db: Session) -> None:
    _as(db_client, db, Role.ADMIN)
    _, staging, _ = await _environments(db_client)

    response = await _patch(
        db_client, staging["id"], {"policy": {"promote_from_environment_id": None}}
    )

    assert response.status_code == 200
    assert response.json()["policy"]["promote_from_environment_id"] is None
