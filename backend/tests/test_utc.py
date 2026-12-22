"""Timestamps are stored in UTC and returned as unambiguous instants (SCRUM-102).

The session's time zone is moved away from UTC on purpose: psycopg returns ``timestamptz``
values in that zone, so anything that assumes UTC without converting shows up here.
"""

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import DateTime, text
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.db.base import Base
from app.models import DeploymentEvent, HealthCheck
from app.models.enums import (
    DeploymentStatus,
    EnvironmentType,
    EventSource,
    HealthCheckKind,
    HealthCheckOutcome,
)
from app.services import ai_analysis_service
from app.services.audit import Actor, AuditTarget, record_audit
from tests.conftest import sign_in
from tests.factories import (
    make_application,
    make_approval_request,
    make_release,
    make_standard_environments,
    make_workspace,
    make_workspace_user,
)

ZONE = "America/New_York"


def _move_session_zone(db: Session) -> None:
    db.flush()
    db.execute(text(f"SET LOCAL TIME ZONE '{ZONE}'"))
    db.expire_all()  # otherwise the objects keep the UTC values they were built with


def _next_utc_midnight() -> datetime:
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return today + timedelta(days=2)


def _instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    assert parsed.utcoffset() is not None, value
    return parsed


def test_every_datetime_column_stores_a_time_zone() -> None:
    columns = [
        column
        for table in Base.metadata.tables.values()
        for column in table.columns
        if isinstance(column.type, DateTime)
    ]

    assert columns
    assert [str(c) for c in columns if not getattr(c.type, "timezone", False)] == []


async def test_deployments_approvals_and_audit_return_instants_with_an_offset(
    db_client: AsyncClient, db: Session
) -> None:
    workspace = make_workspace(db)
    user = make_workspace_user(db, workspace, Role.ADMIN)
    sign_in(db_client, db, user.id, workspace.id)
    application = make_application(db, workspace)
    environments = make_standard_environments(db, application)
    expires_at = _next_utc_midnight() + timedelta(seconds=30)
    deployment = make_approval_request(
        db,
        make_release(db, application),
        environments[EnvironmentType.PRODUCTION],
        expires_at=expires_at,
    )
    created_at = datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    deployment.created_at = created_at
    log = record_audit(
        db,
        Actor.user(workspace.id, user.id),
        "deployment.requested",
        AuditTarget("deployment", deployment.id),
    )
    db.flush()
    logged_at = log.created_at
    deployment_id = str(deployment.id)
    _move_session_zone(db)

    deployments = (await db_client.get("/api/v1/deployments")).json()["items"]
    approvals = (await db_client.get("/api/v1/approvals")).json()["items"]
    logs = (await db_client.get("/api/v1/audit-logs")).json()["items"]

    assert db.execute(text("SHOW TIME ZONE")).scalar_one() == ZONE
    assert [item["deployment_id"] for item in approvals] == [deployment_id]
    listed = _instant(deployments[0]["created_at"])
    assert listed == created_at
    assert listed.utcoffset() != timedelta(0)  # the zone took effect, and the offset says so
    assert _instant(approvals[0]["created_at"]) == created_at
    assert _instant(approvals[0]["approval_expires_at"]) == expires_at
    assert _instant(logs[0]["created_at"]) == logged_at


def test_ai_evidence_times_are_utc_whatever_the_session_zone(db: Session) -> None:
    workspace = make_workspace(db)
    application = make_application(db, workspace)
    environment = make_standard_environments(db, application)[EnvironmentType.PRODUCTION]
    deployment = make_approval_request(db, make_release(db, application), environment)
    at = datetime(2026, 11, 1, 0, 0, 5, tzinfo=UTC)
    db.add(
        DeploymentEvent(
            workspace_id=workspace.id,
            deployment_id=deployment.id,
            to_status=DeploymentStatus.AWAITING_APPROVAL.value,
            source=EventSource.USER.value,
            created_at=at,
        )
    )
    db.add(
        HealthCheck(
            workspace_id=workspace.id,
            environment_id=environment.id,
            deployment_id=deployment.id,
            kind=HealthCheckKind.VERIFICATION.value,
            outcome=HealthCheckOutcome.FAIL.value,
            checked_at=at,
            http_status=503,
            response_time_ms=87,
        )
    )
    workspace_id, deployment_id = workspace.id, deployment.id
    _move_session_zone(db)

    events = ai_analysis_service._event_evidence(db, workspace_id, deployment_id)
    checks = ai_analysis_service._check_evidence(db, workspace_id, deployment_id)

    assert events.text.startswith("00:00:05Z ")
    assert checks.text.startswith("00:00:05Z ")
