"""``POST /deployments`` (SCRUM-46): who may request, promotion evidence, approval-gated
environments, scoping and the one-active-deployment rule; plus the Sprint 2 verify placeholder.
"""

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import (
    Application,
    AuditLog,
    Deployment,
    DeploymentEvent,
    Environment,
    Job,
    Release,
    User,
    Workspace,
)
from app.models.enums import ApplicationStatus, DeploymentStatus, EnvironmentType, EventSource
from app.schemas.jobs import JobKind
from app.services import deployment_service
from app.services.audit import Actor
from app.worker.handlers.deployments import verify_spec
from app.worker.runner import Worker, WorkerConfig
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

URL = "/api/v1/deployments"
ORIGIN = {"Origin": SITE_ORIGIN}
E = EnvironmentType


def _setup(
    db: Session, workspace: Workspace | None = None
) -> tuple[Application, dict[EnvironmentType, Environment], Release]:
    application = make_application(db, workspace or make_workspace(db))
    environments = make_standard_environments(db, application)
    return application, environments, make_release(db, application)


def _as(client: AsyncClient, db: Session, workspace_id: uuid.UUID, role: Role) -> uuid.UUID:
    user = make_workspace_user(db, db.get(Workspace, workspace_id), role)  # type: ignore[arg-type]
    sign_in(client, db, user.id, workspace_id)
    return user.id


def _body(release: Release, environment: Environment, **extra: Any) -> dict[str, Any]:
    return {"release_id": str(release.id), "environment_id": str(environment.id), **extra}


def _succeeded_in(db: Session, release: Release, environment: Environment) -> None:
    make_deployment(db, release, environment, DeploymentStatus.SUCCEEDED)


@pytest.mark.parametrize("role", [Role.ADMIN, Role.DEVELOPER])
async def test_a_promoted_release_is_queued_for_staging(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    application, environments, release = _setup(db)
    _succeeded_in(db, release, environments[E.DEVELOPMENT])
    user_id = _as(db_client, db, application.workspace_id, role)

    response = await db_client.post(
        URL, json=_body(release, environments[E.STAGING], reason="QA run"), headers=ORIGIN
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert (body["status"], body["operation_type"]) == ("queued", "deploy")
    assert (body["requested_by"], body["reason"]) == (str(user_id), "QA run")
    assert body["workflow_run_id"] is None
    deployment_id = uuid.UUID(body["id"])
    job = db.scalars(
        select(Job).where(Job.dedupe_key == f"deployment.dispatch:{deployment_id}")
    ).one()
    assert job.kind == JobKind.DISPATCH_DEPLOYMENT.value
    audit = db.scalars(select(AuditLog).where(AuditLog.target_id == deployment_id)).one()
    assert (audit.action, audit.actor_id) == ("deployment.requested", user_id)


async def test_development_needs_no_promotion(db_client: AsyncClient, db: Session) -> None:
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )
    assert response.status_code == 202


@pytest.mark.parametrize("role", [Role.REVIEWER, Role.VIEWER])
async def test_reviewers_and_viewers_cannot_request(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, role)

    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )

    assert response.status_code == 403
    assert db.scalars(select(Deployment).where(Deployment.release_id == release.id)).all() == []


async def test_another_workspaces_release_or_environment_is_404(
    db_client: AsyncClient, db: Session
) -> None:
    _, other_environments, other_release = _setup(db)
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, Role.ADMIN)

    foreign_release = await db_client.post(
        URL, json=_body(other_release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )
    foreign_environment = await db_client.post(
        URL, json=_body(release, other_environments[E.DEVELOPMENT]), headers=ORIGIN
    )

    assert foreign_release.status_code == 404
    assert foreign_environment.status_code == 404


async def test_an_environment_of_another_application_is_422(
    db_client: AsyncClient, db: Session
) -> None:
    application, _, release = _setup(db)
    _, sibling_environments, _ = _setup(db, db.get(Workspace, application.workspace_id))
    _as(db_client, db, application.workspace_id, Role.ADMIN)

    response = await db_client.post(
        URL, json=_body(release, sibling_environments[E.DEVELOPMENT]), headers=ORIGIN
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "environment_mismatch"


async def test_staging_without_a_succeeded_development_deployment_is_refused(
    db_client: AsyncClient, db: Session
) -> None:
    application, environments, release = _setup(db)
    # A failed attempt is no evidence.
    make_deployment(db, release, environments[E.DEVELOPMENT], DeploymentStatus.FAILED)
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)

    response = await db_client.post(
        URL, json=_body(release, environments[E.STAGING]), headers=ORIGIN
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "promotion_required"
    assert error["details"]["promote_from_environment_id"] == str(environments[E.DEVELOPMENT].id)


async def test_production_waits_for_approval_with_the_policy_frozen(
    db_client: AsyncClient, db: Session
) -> None:
    application, environments, release = _setup(db)
    _succeeded_in(db, release, environments[E.STAGING])
    user_id = _as(db_client, db, application.workspace_id, Role.ADMIN)
    before = datetime.now(UTC)

    response = await db_client.post(
        URL, json=_body(release, environments[E.PRODUCTION]), headers=ORIGIN
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "awaiting_approval"
    deployment = db.get(Deployment, uuid.UUID(body["id"]))
    assert deployment is not None
    assert deployment.policy_snapshot["requires_approval"] is True
    assert deployment.approval_expires_at is not None
    ttl = timedelta(hours=deployment.policy_snapshot["approval_ttl_hours"])
    assert abs(deployment.approval_expires_at - (before + ttl)) < timedelta(minutes=1)
    # Nothing is dispatched until a reviewer approves.
    assert db.scalars(select(Job).where(Job.dedupe_key.like("deployment.dispatch:%"))).all() == []
    audit = db.scalars(select(AuditLog).where(AuditLog.target_id == deployment.id)).one()
    assert (audit.action, audit.actor_id) == ("deployment.requested", user_id)


async def test_a_busy_environment_is_409(db_client: AsyncClient, db: Session) -> None:
    application, environments, release = _setup(db)
    make_deployment(
        db, make_release(db, application), environments[E.DEVELOPMENT], DeploymentStatus.QUEUED
    )
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "environment_busy"
    assert table_counts(db) == before  # refused by the index: no deployment, event, audit or job


async def test_an_archived_application_is_409(db_client: AsyncClient, db: Session) -> None:
    application, environments, release = _setup(db)
    application.status = ApplicationStatus.ARCHIVED.value
    db.flush()
    _as(db_client, db, application.workspace_id, Role.ADMIN)

    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "application_archived"


@pytest.mark.parametrize(
    "extra",
    [{"reason": "x" * 501}, {"status": "succeeded"}, {"workflow_run_id": 1}],
    ids=["long-reason", "status", "run-id"],
)
async def test_a_request_cannot_carry_more_than_its_fields(
    db_client: AsyncClient, db: Session, extra: dict[str, Any]
) -> None:
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, Role.ADMIN)
    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT], **extra), headers=ORIGIN
    )
    assert response.status_code == 422


# --- Verification without a health URL (the rest is in test_verification.py) ----------------


async def test_verifying_succeeds_at_once_when_the_environment_has_no_health_url(
    db: Session,
) -> None:
    application, environments, release = _setup(db)
    deployment = make_deployment(
        db, release, environments[E.DEVELOPMENT], DeploymentStatus.DEPLOYING
    )
    deployment_service.transition(
        db,
        deployment,
        DeploymentStatus.VERIFYING,
        actor=Actor.system(application.workspace_id),
        source=EventSource.WEBHOOK,
    )
    db.commit()
    worker = Worker(
        session=lambda: nullcontext(db),
        jobs={JobKind.VERIFY_DEPLOYMENT.value: verify_spec(allow_private=False)},
        config=WorkerConfig(),
        clock=lambda: datetime.now(UTC),
    )

    assert await worker.run_once() == 1

    db.expire_all()
    row = db.get(Deployment, deployment.id)
    assert row is not None
    assert (row.status, row.error_code) == ("succeeded", None)
    assert row.finished_at is not None
    environment = db.get(Environment, environments[E.DEVELOPMENT].id)
    assert environment is not None and environment.current_deployment_id == deployment.id


# --- Idempotency-Key and cancel (SCRUM-57) ---------------------------------------------------


def _key(key: str) -> dict[str, str]:
    return {**ORIGIN, "Idempotency-Key": key}


def _dispatch_job_rows(db: Session) -> list[Job]:
    return list(db.scalars(select(Job).where(Job.dedupe_key.like("deployment.dispatch:%"))))


async def test_the_same_key_returns_the_same_deployment(
    db_client: AsyncClient, db: Session
) -> None:
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    body = _body(release, environments[E.DEVELOPMENT], reason="again")

    first = await db_client.post(URL, json=body, headers=_key("k-1"))
    after_first = table_counts(db)
    second = await db_client.post(URL, json=body, headers=_key("k-1"))

    assert (first.status_code, second.status_code) == (202, 202)
    assert first.json()["id"] == second.json()["id"]
    assert table_counts(db) == after_first  # a replay writes nothing
    deployment_id = uuid.UUID(first.json()["id"])
    assert len(_dispatch_job_rows(db)) == 1
    audit = db.scalars(select(AuditLog).where(AuditLog.target_id == deployment_id)).all()
    assert len(audit) == 1
    assert db.scalar(select(func.count()).select_from(Deployment)) == 1


@pytest.mark.parametrize("change", ["reason", "environment"])
async def test_a_reused_key_with_another_request_is_422(
    db_client: AsyncClient, db: Session, change: str
) -> None:
    application, environments, release = _setup(db)
    _succeeded_in(db, release, environments[E.DEVELOPMENT])
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    first = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT], reason="one"), headers=_key("k-2")
    )
    assert first.status_code == 202
    other = (
        _body(release, environments[E.DEVELOPMENT], reason="two")
        if change == "reason"
        else _body(release, environments[E.STAGING], reason="one")
    )
    before = table_counts(db)

    response = await db_client.post(URL, json=other, headers=_key("k-2"))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "idempotency_key_reused"
    assert table_counts(db) == before


async def test_a_reused_key_by_another_caller_is_422(db_client: AsyncClient, db: Session) -> None:
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    body = _body(release, environments[E.DEVELOPMENT])
    assert (await db_client.post(URL, json=body, headers=_key("k-3"))).status_code == 202
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await db_client.post(URL, json=body, headers=_key("k-3"))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "idempotency_key_reused"
    assert table_counts(db) == before


async def test_the_same_key_in_another_workspace_creates_its_own(
    db_client: AsyncClient, db: Session
) -> None:
    ids = []
    for _ in range(2):
        application, environments, release = _setup(db)
        _as(db_client, db, application.workspace_id, Role.DEVELOPER)
        response = await db_client.post(
            URL, json=_body(release, environments[E.DEVELOPMENT]), headers=_key("shared")
        )
        assert response.status_code == 202
        ids.append(response.json()["id"])
    assert ids[0] != ids[1]


@pytest.mark.parametrize("key", ["x" * 256, "has space", ""])
async def test_a_malformed_key_is_422(db_client: AsyncClient, db: Session, key: str) -> None:
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=_key(key)
    )

    assert response.status_code == 422
    assert table_counts(db) == before


async def test_no_key_means_no_deduplication(db_client: AsyncClient, db: Session) -> None:
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    body = _body(release, environments[E.DEVELOPMENT])
    first = await db_client.post(URL, json=body, headers=ORIGIN)
    assert first.status_code == 202
    # The first is still Queued: finish it so the environment is free for the second.
    deployment = db.get(Deployment, uuid.UUID(first.json()["id"]))
    assert deployment is not None
    deployment.status = DeploymentStatus.SUCCEEDED.value
    db.flush()

    second = await db_client.post(URL, json=body, headers=ORIGIN)

    assert second.status_code == 202
    assert first.json()["id"] != second.json()["id"]


async def test_a_lost_race_on_the_key_returns_the_winner(
    db_client: AsyncClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two first requests: the loser's pre-check saw nothing, its insert hits the unique index
    and it answers with the row the winner committed."""
    application, environments, release = _setup(db)
    user_id = _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    winner = deployment_service.create_deployment(
        db,
        release=release,
        environment=environments[E.DEVELOPMENT],
        status=DeploymentStatus.QUEUED,
        actor=Actor.user(application.workspace_id, user_id),
        source=EventSource.USER,
        idempotency_key="race",
    )
    db.commit()
    real = deployment_service._replay
    calls: list[int] = []

    def replay(*args: Any, **kwargs: Any) -> Deployment | None:
        calls.append(1)
        return None if len(calls) == 1 else real(*args, **kwargs)

    monkeypatch.setattr(deployment_service, "_replay", replay)
    before = table_counts(db)

    response = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=_key("race")
    )

    assert response.status_code == 202, response.text
    assert response.json()["id"] == str(winner.id)
    assert table_counts(db) == before
    assert len(calls) == 2


async def test_cancel_an_awaiting_request(db_client: AsyncClient, db: Session) -> None:
    application, environments, release = _setup(db)
    _succeeded_in(db, release, environments[E.STAGING])
    user_id = _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    created = await db_client.post(
        URL, json=_body(release, environments[E.PRODUCTION]), headers=ORIGIN
    )
    deployment_id = uuid.UUID(created.json()["id"])

    response = await db_client.post(f"{URL}/{deployment_id}/cancel", headers=ORIGIN)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "cancelled" and body["finished_at"] is not None
    audit = db.scalars(
        select(AuditLog).where(
            AuditLog.target_id == deployment_id, AuditLog.action == "deployment.cancelled"
        )
    ).all()
    assert len(audit) == 1 and audit[0].actor_id == user_id
    events = db.scalars(
        select(DeploymentEvent)
        .where(DeploymentEvent.deployment_id == deployment_id)
        .order_by(DeploymentEvent.created_at)
    ).all()
    assert "cancelled" in {e.to_status for e in events}


async def test_an_admin_cancels_a_queued_deployment_before_its_job_starts(
    db_client: AsyncClient, db: Session
) -> None:
    application, environments, release = _setup(db)
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    created = await db_client.post(
        URL, json=_body(release, environments[E.DEVELOPMENT]), headers=ORIGIN
    )
    assert created.json()["status"] == "queued"
    _as(db_client, db, application.workspace_id, Role.ADMIN)

    response = await db_client.post(f"{URL}/{created.json()['id']}/cancel", headers=ORIGIN)

    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"


@pytest.mark.parametrize("role", [Role.REVIEWER, Role.VIEWER])
async def test_reviewers_and_viewers_cannot_cancel(
    db_client: AsyncClient, db: Session, role: Role
) -> None:
    application, environments, release = _setup(db)
    deployment = make_deployment(
        db, release, environments[E.DEVELOPMENT], DeploymentStatus.AWAITING_APPROVAL
    )
    _as(db_client, db, application.workspace_id, role)
    before = table_counts(db)

    response = await db_client.post(f"{URL}/{deployment.id}/cancel", headers=ORIGIN)

    assert response.status_code == 403
    assert table_counts(db) == before
    assert deployment.status == "awaiting_approval"


@pytest.mark.parametrize("target", ["production", "development"])
async def test_a_developer_cannot_cancel_someone_elses_request(
    db_client: AsyncClient, db: Session, target: str
) -> None:
    """Guide §8.1: Awaiting approval / Queued → Cancelled is for the requester or an Admin."""
    application, environments, release = _setup(db)
    _succeeded_in(db, release, environments[E.STAGING])
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    created = await db_client.post(
        URL, json=_body(release, environments[E(target)]), headers=ORIGIN
    )
    assert created.json()["status"] == ("awaiting_approval" if target == "production" else "queued")
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await db_client.post(f"{URL}/{created.json()['id']}/cancel", headers=ORIGIN)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "not_requester"
    assert table_counts(db) == before


async def test_a_developer_cannot_cancel_an_auto_deploy(
    db_client: AsyncClient, db: Session
) -> None:
    application, environments, release = _setup(db)
    deployment = make_deployment(db, release, environments[E.DEVELOPMENT], DeploymentStatus.QUEUED)
    _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    before = table_counts(db)

    response = await db_client.post(f"{URL}/{deployment.id}/cancel", headers=ORIGIN)

    assert response.status_code == 403
    assert table_counts(db) == before


async def test_an_admin_cancels_someone_elses_awaiting_request(
    db_client: AsyncClient, db: Session
) -> None:
    application, environments, release = _setup(db)
    requester = make_workspace_user(
        db,
        db.get(Workspace, application.workspace_id),  # type: ignore[arg-type]
        Role.DEVELOPER,
    )
    deployment = make_approval_request(
        db, release, environments[E.PRODUCTION], requested_by=requester
    )
    _as(db_client, db, application.workspace_id, Role.ADMIN)

    response = await db_client.post(f"{URL}/{deployment.id}/cancel", headers=ORIGIN)

    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"


async def test_cancel_an_overdue_request_is_409_expired(
    db_client: AsyncClient, db: Session
) -> None:
    """Past its TTL but not yet swept: the sweep owns it, so it ends Expired, not Cancelled."""
    application, environments, release = _setup(db)
    requester_id = _as(db_client, db, application.workspace_id, Role.DEVELOPER)
    requester = db.get(User, requester_id)
    deployment = make_approval_request(
        db,
        release,
        environments[E.PRODUCTION],
        requested_by=requester,
        expires_at=datetime.now(UTC) - timedelta(seconds=30),
    )
    before = table_counts(db)

    response = await db_client.post(f"{URL}/{deployment.id}/cancel", headers=ORIGIN)

    assert response.status_code == 409
    error = response.json()["error"]
    assert (error["code"], error["details"]["status"]) == ("not_cancellable", "expired")
    assert table_counts(db) == before
    assert deployment.status == "awaiting_approval"


async def test_cancel_in_another_workspace_is_404(db_client: AsyncClient, db: Session) -> None:
    _, environments, release = _setup(db)
    deployment = make_deployment(
        db, release, environments[E.DEVELOPMENT], DeploymentStatus.AWAITING_APPROVAL
    )
    other, _, _ = _setup(db)
    _as(db_client, db, other.workspace_id, Role.ADMIN)
    before = table_counts(db)

    response = await db_client.post(f"{URL}/{deployment.id}/cancel", headers=ORIGIN)

    assert response.status_code == 404
    assert table_counts(db) == before


async def test_cancel_a_deploying_deployment_is_409(db_client: AsyncClient, db: Session) -> None:
    application, environments, release = _setup(db)
    deployment = make_deployment(
        db, release, environments[E.DEVELOPMENT], DeploymentStatus.DEPLOYING
    )
    _as(db_client, db, application.workspace_id, Role.ADMIN)
    before = table_counts(db)

    response = await db_client.post(f"{URL}/{deployment.id}/cancel", headers=ORIGIN)

    assert response.status_code == 409
    error = response.json()["error"]
    assert (error["code"], error["details"]["status"]) == ("not_cancellable", "deploying")
    assert table_counts(db) == before
