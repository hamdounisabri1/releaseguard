"""The approval expiry sweep (SCRUM-56): an Awaiting approval deployment past its
``approval_expires_at`` becomes Expired, with an event and an audit entry, and a decision that
arrives afterwards is refused.
"""

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.permissions import Role
from app.models import ApprovalDecision, AuditLog, Deployment, DeploymentEvent
from app.models.enums import DeploymentStatus, EnvironmentType
from app.worker.sweeps import default_sweeps, expire_approvals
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

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def _request(db: Session, *, expires_at: datetime) -> Deployment:
    application = make_application(db, make_workspace(db))
    production = make_standard_environments(db, application)[EnvironmentType.PRODUCTION]
    release = make_release(db, application)
    return make_approval_request(db, release, production, expires_at=expires_at)


def _fresh(db: Session, deployment: Deployment) -> Deployment:
    db.expire_all()
    row = db.get(Deployment, deployment.id)
    assert row is not None
    return row


def test_a_past_due_request_expires_with_an_event_and_an_audit_entry(db: Session) -> None:
    due = _request(db, expires_at=NOW - timedelta(minutes=1))

    assert expire_approvals(db, NOW) == 1

    row = _fresh(db, due)
    assert row.status == DeploymentStatus.EXPIRED.value
    assert row.finished_at == NOW
    [event] = db.scalars(
        select(DeploymentEvent).where(
            DeploymentEvent.deployment_id == due.id, DeploymentEvent.to_status == "expired"
        )
    ).all()
    assert (event.from_status, event.source) == ("awaiting_approval", "worker")
    assert event.details["reason"] == "approval_ttl"
    [audit] = db.scalars(
        select(AuditLog).where(
            AuditLog.target_id == due.id, AuditLog.action == "deployment.expired"
        )
    ).all()
    assert (audit.actor_type, audit.actor_id) == ("system", None)


def test_a_request_not_yet_due_and_a_queued_deployment_are_untouched(db: Session) -> None:
    waiting = _request(db, expires_at=NOW + timedelta(minutes=1))
    application = make_application(db, make_workspace(db))
    staging = make_standard_environments(db, application)[EnvironmentType.STAGING]
    queued = make_deployment(db, make_release(db, application), staging)
    before = table_counts(db)

    assert expire_approvals(db, NOW) == 0

    assert _fresh(db, waiting).status == DeploymentStatus.AWAITING_APPROVAL.value
    assert _fresh(db, queued).status == DeploymentStatus.QUEUED.value
    assert table_counts(db) == before


def test_running_the_sweep_twice_is_harmless(db: Session) -> None:
    _request(db, expires_at=NOW - timedelta(hours=1))
    assert expire_approvals(db, NOW) == 1
    before = table_counts(db)

    assert expire_approvals(db, NOW) == 0

    assert table_counts(db) == before


def test_the_sweep_expires_requests_of_every_workspace(db: Session) -> None:
    first = _request(db, expires_at=NOW - timedelta(minutes=5))
    second = _request(db, expires_at=NOW - timedelta(minutes=1))
    assert first.workspace_id != second.workspace_id

    assert expire_approvals(db, NOW) == 2

    assert _fresh(db, first).status == DeploymentStatus.EXPIRED.value
    assert _fresh(db, second).status == DeploymentStatus.EXPIRED.value


async def test_a_decision_after_expiry_is_refused(db_client: AsyncClient, db: Session) -> None:
    workspace = make_workspace(db)
    application = make_application(db, workspace)
    environments = make_standard_environments(db, application)
    release = make_release(db, application)
    request = make_approval_request(
        db,
        release,
        environments[EnvironmentType.PRODUCTION],
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    assert expire_approvals(db, datetime.now(UTC)) == 1
    reviewer = make_workspace_user(db, workspace, Role.REVIEWER)
    sign_in(db_client, db, reviewer.id, workspace.id)
    before = table_counts(db)

    response = await db_client.post(
        f"/api/v1/deployments/{request.id}/decisions",
        json={"decision": "approve"},
        headers={"Origin": SITE_ORIGIN},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "approval_expired"
    assert table_counts(db) == before
    assert not db.scalars(
        select(ApprovalDecision).where(ApprovalDecision.deployment_id == request.id)
    ).all()


def test_the_default_sweeps_include_expire_approvals() -> None:
    settings = Settings(_env_file=None, env="local", site_origin=SITE_ORIGIN, cors_origins=[])

    sweeps = {sweep.name: sweep for sweep in default_sweeps(settings)}

    assert sweeps["expire_approvals"].interval == timedelta(seconds=60)
