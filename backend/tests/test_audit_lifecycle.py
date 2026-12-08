"""The audit trail of a deployment's approval lifecycle (SCRUM-58): one action per step
(requested, approved, dispatched, verifying, finished, and rejected / cancelled / expired), who
did it, and that a refused action writes no success entry.
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.permissions import Role
from app.models import AuditLog, Deployment, Environment, Release, User, Workspace
from app.models.enums import (
    ApprovalDecisionType,
    DeploymentErrorCode,
    DeploymentStatus,
    EnvironmentType,
    EventSource,
)
from app.schemas.approvals import DecisionCreate
from app.schemas.deployments import DeploymentCreate
from app.services import approval_service, deployment_service
from app.services.audit import Actor
from app.services.auth_service import Principal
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

E = EnvironmentType
S = DeploymentStatus


def _principal(workspace: Workspace, user: User, role: Role) -> Principal:
    return Principal(user.id, workspace.id, role, uuid4())


def _entries(db: Session, deployment: Deployment) -> list[AuditLog]:
    return list(db.scalars(select(AuditLog).where(AuditLog.target_id == deployment.id)))


def _actions(db: Session, deployment: Deployment) -> set[str]:
    return {entry.action for entry in _entries(db, deployment)}


def _new_actions(db: Session, deployment: Deployment, seen: set[str]) -> set[str]:
    return _actions(db, deployment) - seen


def _world(db: Session) -> tuple[Workspace, dict[E, Environment], Release]:
    workspace = make_workspace(db)
    application = make_application(db, workspace)
    environments = make_standard_environments(db, application)
    release = make_release(db, application)
    make_deployment(db, release, environments[E.STAGING], S.SUCCEEDED)
    return workspace, environments, release


def _move(db: Session, deployment: Deployment, to: DeploymentStatus) -> None:
    deployment_service.transition(
        db,
        deployment,
        to,
        actor=Actor.system(deployment.workspace_id),
        source=EventSource.WORKER,
    )


def test_a_deployment_leaves_one_audit_entry_per_lifecycle_step(db: Session) -> None:
    workspace, environments, release = _world(db)
    developer = make_workspace_user(db, workspace, Role.DEVELOPER)
    reviewer = make_workspace_user(db, workspace, Role.REVIEWER)

    deployment = deployment_service.request_deployment(
        db,
        _principal(workspace, developer, Role.DEVELOPER),
        DeploymentCreate(release_id=release.id, environment_id=environments[E.PRODUCTION].id),
    )
    assert _actions(db, deployment) == {"deployment.requested"}
    seen = _actions(db, deployment)

    approval_service.decide(
        db,
        _principal(workspace, reviewer, Role.REVIEWER),
        deployment.id,
        DecisionCreate(decision=ApprovalDecisionType.APPROVE),
    )
    assert _new_actions(db, deployment, seen) == {
        "deployment.approval_decided",
        "deployment.approved",
    }
    seen = _actions(db, deployment)

    steps = [
        (S.DEPLOYING, "deployment.dispatched"),
        (S.VERIFYING, "deployment.verifying"),
        (S.SUCCEEDED, "deployment.finished"),
    ]
    for to_status, action in steps:
        _move(db, deployment, to_status)
        assert _new_actions(db, deployment, seen) == {action}
        seen = _actions(db, deployment)

    by_action = {entry.action: entry for entry in _entries(db, deployment)}
    for entry in by_action.values():
        assert (entry.target_type, entry.target_id) == ("deployment", deployment.id)
        assert entry.workspace_id == workspace.id
        assert entry.details_json
    # People are named; the worker's steps are the system's.
    assert (
        by_action["deployment.requested"].actor_type,
        by_action["deployment.requested"].actor_id,
    ) == (
        "user",
        developer.id,
    )
    for action in ("deployment.approval_decided", "deployment.approved"):
        assert by_action[action].actor_id == reviewer.id
    for action in ("deployment.dispatched", "deployment.verifying", "deployment.finished"):
        assert (by_action[action].actor_type, by_action[action].actor_id) == ("system", None)


@pytest.mark.parametrize(
    ("finish", "action"),
    [(S.FAILED, "deployment.finished"), (S.UNHEALTHY, "deployment.finished")],
)
def test_every_way_a_run_ends_is_a_finished_entry(
    db: Session, finish: DeploymentStatus, action: str
) -> None:
    _, environments, release = _world(db)
    deployment = make_deployment(db, release, environments[E.DEVELOPMENT], S.DEPLOYING)
    if finish is S.UNHEALTHY:
        _move(db, deployment, S.VERIFYING)
        _move(db, deployment, S.UNHEALTHY)
    else:
        deployment_service.transition(
            db,
            deployment,
            S.FAILED,
            actor=Actor.system(deployment.workspace_id),
            source=EventSource.WORKER,
            error_code=DeploymentErrorCode.RUN_FAILED,
        )
    assert action in _actions(db, deployment)


def test_a_rejection_a_cancellation_and_an_expiry_each_have_their_own_action(db: Session) -> None:
    workspace, environments, release = _world(db)
    requester = make_workspace_user(db, workspace, Role.DEVELOPER)
    reviewer = make_workspace_user(db, workspace, Role.REVIEWER)
    production = environments[E.PRODUCTION]

    rejected = make_approval_request(db, release, production, requested_by=requester)
    approval_service.decide(
        db,
        _principal(workspace, reviewer, Role.REVIEWER),
        rejected.id,
        DecisionCreate(decision=ApprovalDecisionType.REJECT),
    )
    assert {"deployment.rejected", "deployment.approval_decided"} <= _actions(db, rejected)
    assert "deployment.approved" not in _actions(db, rejected)

    cancelled = make_approval_request(db, release, production, requested_by=requester)
    deployment_service.cancel_deployment(
        db, _principal(workspace, requester, Role.DEVELOPER), cancelled.id
    )
    cancelled_entry = next(
        entry for entry in _entries(db, cancelled) if entry.action == "deployment.cancelled"
    )
    assert cancelled_entry.actor_id == requester.id

    expired = make_approval_request(
        db, release, production, requested_by=requester, expires_at=datetime.now(UTC) - timedelta(1)
    )
    assert deployment_service.expire_approval(db, workspace.id, expired.id, now=datetime.now(UTC))
    expired_entry = next(
        entry for entry in _entries(db, expired) if entry.action == "deployment.expired"
    )
    assert (expired_entry.actor_type, expired_entry.actor_id) == ("system", None)


def test_a_refused_decision_writes_no_approval_entry(db: Session) -> None:
    workspace, environments, release = _world(db)
    workspace.settings = {"block_self_approval": True}
    admin = make_workspace_user(db, workspace, Role.ADMIN)
    deployment = make_approval_request(db, release, environments[E.PRODUCTION], requested_by=admin)
    expired = make_approval_request(
        db,
        release,
        environments[E.PRODUCTION],
        requested_by=make_workspace_user(db, workspace, Role.DEVELOPER),
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    principal = _principal(workspace, admin, Role.ADMIN)
    before = table_counts(db)

    for target in (deployment, expired):
        with pytest.raises(AppError):
            approval_service.decide(
                db, principal, target.id, DecisionCreate(decision=ApprovalDecisionType.APPROVE)
            )

    assert table_counts(db) == before
    for target in (deployment, expired):
        assert _actions(db, target) == set()


def test_a_refused_cancel_writes_no_cancelled_entry(db: Session) -> None:
    workspace, environments, release = _world(db)
    developer = make_workspace_user(db, workspace, Role.DEVELOPER)
    deploying = make_deployment(db, release, environments[E.DEVELOPMENT], S.DEPLOYING)
    before = table_counts(db)

    with pytest.raises(AppError):
        deployment_service.cancel_deployment(
            db, _principal(workspace, developer, Role.DEVELOPER), deploying.id
        )

    assert table_counts(db) == before
    assert "deployment.cancelled" not in _actions(db, deploying)


def test_a_request_for_a_busy_environment_writes_no_requested_entry(db: Session) -> None:
    workspace, environments, release = _world(db)
    developer = make_workspace_user(db, workspace, Role.DEVELOPER)
    make_deployment(db, release, environments[E.DEVELOPMENT], S.DEPLOYING)
    before = table_counts(db)

    with pytest.raises(AppError):
        deployment_service.request_deployment(
            db,
            _principal(workspace, developer, Role.DEVELOPER),
            DeploymentCreate(release_id=release.id, environment_id=environments[E.DEVELOPMENT].id),
        )

    assert table_counts(db) == before
    assert not db.scalars(select(AuditLog).where(AuditLog.action == "deployment.requested")).all()
