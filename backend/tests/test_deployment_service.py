"""The deployment state machine (SCRUM-42, guide §8): every allowed transition, every forbidden
pair, and the side effects of a transition (event, audit entry, follow-up job, timestamps).
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditLog, Deployment, DeploymentEvent, Environment, Job
from app.models.enums import DeploymentErrorCode, DeploymentStatus, EventSource
from app.schemas.environments import EnvironmentPolicy
from app.schemas.jobs import JobKind
from app.services import deployment_service
from app.services.audit import Actor
from app.services.deployment_service import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATUSES,
    EnvironmentBusyError,
    InvalidTransitionError,
)
from tests.factories import (
    make_application,
    make_deployment,
    make_environment,
    make_release,
    make_workspace,
)

S = DeploymentStatus
ALLOWED = [(a, b) for a, targets in ALLOWED_TRANSITIONS.items() for b in sorted(targets)]
FORBIDDEN = [
    (a, b) for a in DeploymentStatus for b in DeploymentStatus if b not in ALLOWED_TRANSITIONS[a]
]
# The job each target state enqueues (backend.md); every other state enqueues none. Failed and
# Unhealthy enqueue the AI analysis job only when AI is enabled (off in tests: tests/conftest.py;
# tests/test_ai_analysis_job.py covers it on).
FOLLOW_UP = {S.QUEUED: JobKind.DISPATCH_DEPLOYMENT, S.VERIFYING: JobKind.VERIFY_DEPLOYMENT}
# The audit action of each allowed transition (SCRUM-58), written out so a change to
# ``audit_action`` shows up here.
EXPECTED_AUDIT_ACTION = {
    (S.AWAITING_APPROVAL, S.QUEUED): "deployment.approved",
    (S.AWAITING_APPROVAL, S.REJECTED): "deployment.rejected",
    (S.AWAITING_APPROVAL, S.EXPIRED): "deployment.expired",
    (S.AWAITING_APPROVAL, S.CANCELLED): "deployment.cancelled",
    (S.QUEUED, S.DEPLOYING): "deployment.dispatched",
    (S.QUEUED, S.FAILED): "deployment.finished",
    (S.QUEUED, S.CANCELLED): "deployment.cancelled",
    (S.DEPLOYING, S.VERIFYING): "deployment.verifying",
    (S.DEPLOYING, S.FAILED): "deployment.finished",
    (S.VERIFYING, S.SUCCEEDED): "deployment.finished",
    (S.VERIFYING, S.UNHEALTHY): "deployment.finished",
}


def _deployment(db: Session, status: DeploymentStatus) -> Deployment:
    workspace = make_workspace(db)
    application = make_application(db, workspace)
    return make_deployment(
        db, make_release(db, application), make_environment(db, application), status
    )


def _move(db: Session, deployment: Deployment, to: DeploymentStatus) -> None:
    deployment_service.transition(
        db,
        deployment,
        to,
        actor=Actor.system(deployment.workspace_id),
        source=EventSource.WORKER,
        error_code=DeploymentErrorCode.RUN_FAILED if to is S.FAILED else None,
    )


def _events(db: Session, deployment: Deployment) -> list[DeploymentEvent]:
    return list(
        db.scalars(select(DeploymentEvent).where(DeploymentEvent.deployment_id == deployment.id))
    )


def _jobs(db: Session, deployment: Deployment) -> list[Job]:
    return list(
        db.scalars(select(Job).where(Job.payload["deployment_id"].astext == str(deployment.id)))
    )


def _audits(db: Session, deployment: Deployment) -> list[AuditLog]:
    return list(db.scalars(select(AuditLog).where(AuditLog.target_id == deployment.id)))


def test_the_table_matches_the_guide() -> None:
    assert len(ALLOWED) == 11
    assert len(FORBIDDEN) == len(DeploymentStatus) ** 2 - 11
    assert {
        S.SUCCEEDED,
        S.FAILED,
        S.UNHEALTHY,
        S.REJECTED,
        S.EXPIRED,
        S.CANCELLED,
    } == TERMINAL_STATUSES


@pytest.mark.parametrize(("from_status", "to_status"), ALLOWED)
def test_every_allowed_transition_moves_and_records_it(
    db: Session, from_status: DeploymentStatus, to_status: DeploymentStatus
) -> None:
    deployment = _deployment(db, from_status)

    _move(db, deployment, to_status)

    assert deployment.status == to_status.value
    [event] = _events(db, deployment)
    assert (event.from_status, event.to_status, event.source) == (
        from_status.value,
        to_status.value,
        "worker",
    )
    [audit] = _audits(db, deployment)
    assert audit.action == EXPECTED_AUDIT_ACTION[(from_status, to_status)]
    assert audit.actor_type == "system"
    expected = [FOLLOW_UP[to_status].value] if to_status in FOLLOW_UP else []
    jobs = _jobs(db, deployment)
    assert [job.kind for job in jobs] == expected
    assert all(job.workspace_id == deployment.workspace_id for job in jobs)
    if to_status in TERMINAL_STATUSES:
        assert deployment.finished_at is not None


@pytest.mark.parametrize(("from_status", "to_status"), FORBIDDEN)
def test_every_forbidden_pair_is_refused_and_changes_nothing(
    db: Session, from_status: DeploymentStatus, to_status: DeploymentStatus
) -> None:
    deployment = _deployment(db, from_status)

    with pytest.raises(InvalidTransitionError) as caught:
        _move(db, deployment, to_status)

    assert caught.value.status_code == 409
    assert caught.value.code == "invalid_transition"
    db.refresh(deployment)
    assert deployment.status == from_status.value
    assert _events(db, deployment) == []
    assert _audits(db, deployment) == []
    assert _jobs(db, deployment) == []


def test_failed_needs_an_error_code_and_nothing_else_takes_one(db: Session) -> None:
    deployment = _deployment(db, S.QUEUED)
    actor = Actor.system(deployment.workspace_id)
    with pytest.raises(ValueError, match="error_code"):
        deployment_service.transition(
            db, deployment, S.FAILED, actor=actor, source=EventSource.WORKER
        )
    with pytest.raises(ValueError, match="error_code"):
        deployment_service.transition(
            db,
            deployment,
            S.DEPLOYING,
            actor=actor,
            source=EventSource.WORKER,
            error_code=DeploymentErrorCode.RUN_FAILED,
        )
    assert deployment.status == S.QUEUED.value


def test_failed_stores_its_error_code_and_summary(db: Session) -> None:
    deployment = _deployment(db, S.QUEUED)
    deployment_service.transition(
        db,
        deployment,
        S.FAILED,
        actor=Actor.system(deployment.workspace_id),
        source=EventSource.WORKER,
        error_code=DeploymentErrorCode.DISPATCH_FAILED,
        error_summary="GitHub refused the dispatch (422).",
    )
    assert (deployment.error_code, deployment.error_summary) == (
        "dispatch_failed",
        "GitHub refused the dispatch (422).",
    )
    [event] = _events(db, deployment)
    assert event.details["error_code"] == "dispatch_failed"


def test_entering_queued_enqueues_one_dispatch_job(db: Session) -> None:
    deployment = _deployment(db, S.AWAITING_APPROVAL)
    _move(db, deployment, S.QUEUED)
    [job] = _jobs(db, deployment)
    assert job.kind == JobKind.DISPATCH_DEPLOYMENT.value
    assert job.dedupe_key == f"deployment.dispatch:{deployment.id}"
    assert job.workspace_id == deployment.workspace_id


def test_entering_deploying_sets_dispatched_at(db: Session) -> None:
    deployment = _deployment(db, S.QUEUED)
    _move(db, deployment, S.DEPLOYING)
    assert deployment.dispatched_at is not None
    assert deployment.finished_at is None


def test_entering_verifying_points_the_environment_at_it_and_enqueues_verification(
    db: Session,
) -> None:
    deployment = _deployment(db, S.DEPLOYING)
    _move(db, deployment, S.VERIFYING)

    environment = db.get(Environment, deployment.environment_id)
    assert environment is not None
    assert environment.current_deployment_id == deployment.id
    [job] = _jobs(db, deployment)
    assert job.kind == JobKind.VERIFY_DEPLOYMENT.value


def test_create_writes_the_creation_event_and_freezes_the_policy(db: Session) -> None:
    workspace = make_workspace(db)
    application = make_application(db, workspace)
    environment = make_environment(db, application)
    environment.policy = {"auto_deploy_on_release": True}
    release = make_release(db, application)

    deployment = deployment_service.create_deployment(
        db,
        release=release,
        environment=environment,
        status=S.QUEUED,
        actor=Actor.system(workspace.id),
        source=EventSource.POLICY,
    )

    assert deployment.status == "queued"
    # Frozen whole: the stored keys plus every default, so a later default changes nothing.
    assert deployment.policy_snapshot == EnvironmentPolicy(auto_deploy_on_release=True).model_dump(
        mode="json"
    )
    assert deployment.requested_by is None
    [event] = _events(db, deployment)
    assert (event.from_status, event.to_status, event.source) == (None, "queued", "policy")
    assert [job.kind for job in _jobs(db, deployment)] == [JobKind.DISPATCH_DEPLOYMENT.value]


def test_a_second_active_deployment_in_an_environment_is_refused(db: Session) -> None:
    workspace = make_workspace(db)
    application = make_application(db, workspace)
    environment = make_environment(db, application)
    make_deployment(db, make_release(db, application), environment, S.DEPLOYING)

    with pytest.raises(EnvironmentBusyError) as caught:
        deployment_service.create_deployment(
            db,
            release=make_release(db, application),
            environment=environment,
            status=S.QUEUED,
            actor=Actor.system(workspace.id),
            source=EventSource.POLICY,
        )
    assert caught.value.status_code == 409
    assert caught.value.code == "environment_busy"


def test_awaiting_approval_does_not_count_as_active(db: Session) -> None:
    workspace = make_workspace(db)
    application = make_application(db, workspace)
    environment = make_environment(db, application)
    make_deployment(db, make_release(db, application), environment, S.DEPLOYING)

    deployment = deployment_service.create_deployment(
        db,
        release=make_release(db, application),
        environment=environment,
        status=S.AWAITING_APPROVAL,
        actor=Actor.system(workspace.id),
        source=EventSource.POLICY,
        approval_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    assert deployment.status == "awaiting_approval"
    assert _jobs(db, deployment) == []


def test_a_deployment_cannot_be_created_in_a_later_state(db: Session) -> None:
    workspace = make_workspace(db)
    application = make_application(db, workspace)
    with pytest.raises(ValueError, match="starts in"):
        deployment_service.create_deployment(
            db,
            release=make_release(db, application),
            environment=make_environment(db, application),
            status=S.DEPLOYING,
            actor=Actor.system(workspace.id),
            source=EventSource.POLICY,
        )
