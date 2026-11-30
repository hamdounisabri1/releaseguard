"""The deployment state machine (guide §8, ADR-0003). The only code that sets
``deployments.status``.

``transition()`` checks ``ALLOWED_TRANSITIONS``, sets the timestamps and error fields, writes a
``deployment_events`` row and an audit entry, and runs the follow-up work of the new state
(enqueue the dispatch job for Queued; point the environment at the deployment and enqueue the
verification job for Verifying). It runs in the caller's transaction and never commits; callers
hold the deployment's row lock (``repositories.deployments.get_for_update``).
"""

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ConflictError
from app.models import Deployment, DeploymentEvent, Environment, Release
from app.models.deployments import ONE_ACTIVE_PER_ENVIRONMENT
from app.models.enums import (
    DeploymentErrorCode,
    DeploymentStatus,
    EventSource,
    OperationType,
)
from app.repositories import deployments as deployment_repository
from app.repositories import environments as environment_repository
from app.schemas.jobs import DeploymentJobPayload, JobKind
from app.services.audit import Actor, AuditTarget, record_audit
from app.services.jobs import enqueue

S = DeploymentStatus

ALLOWED_TRANSITIONS: Mapping[DeploymentStatus, frozenset[DeploymentStatus]] = MappingProxyType(
    {
        S.AWAITING_APPROVAL: frozenset({S.QUEUED, S.REJECTED, S.EXPIRED, S.CANCELLED}),
        S.QUEUED: frozenset({S.DEPLOYING, S.FAILED, S.CANCELLED}),
        S.DEPLOYING: frozenset({S.VERIFYING, S.FAILED}),
        S.VERIFYING: frozenset({S.SUCCEEDED, S.UNHEALTHY}),
        S.SUCCEEDED: frozenset(),
        S.FAILED: frozenset(),
        S.UNHEALTHY: frozenset(),
        S.REJECTED: frozenset(),
        S.EXPIRED: frozenset(),
        S.CANCELLED: frozenset(),
    }
)
TERMINAL_STATUSES: frozenset[DeploymentStatus] = frozenset(
    status for status, targets in ALLOWED_TRANSITIONS.items() if not targets
)
# A deployment is born in one of these, decided by the environment policy (guide §8.3 rule 1).
INITIAL_STATUSES: frozenset[DeploymentStatus] = frozenset({S.AWAITING_APPROVAL, S.QUEUED})


class InvalidTransitionError(ConflictError):
    code = "invalid_transition"
    message = "The deployment can't move to that state from its current one."


class EnvironmentBusyError(ConflictError):
    code = "environment_busy"
    message = "The environment already has a queued, deploying or verifying deployment."


def _target(deployment: Deployment) -> AuditTarget:
    return AuditTarget("deployment", deployment.id)


def _job(db: Session, deployment: Deployment, kind: JobKind) -> None:
    enqueue(
        db,
        deployment.workspace_id,
        kind,
        DeploymentJobPayload(deployment_id=deployment.id),
        # One job per deployment and kind: a state is entered at most once.
        dedupe_key=f"{kind}:{deployment.id}",
    )


def _follow_up(db: Session, deployment: Deployment, status: DeploymentStatus) -> None:
    if status is S.QUEUED:
        _job(db, deployment, JobKind.DISPATCH_DEPLOYMENT)
    elif status is S.VERIFYING:
        # The new artifact is live from this moment (guide §8.3 rule 8).
        environment = environment_repository.get(
            db, deployment.workspace_id, deployment.environment_id
        )
        if environment is None:  # impossible: composite FK
            raise LookupError("deployment without its environment")
        environment.current_deployment_id = deployment.id
        _job(db, deployment, JobKind.VERIFY_DEPLOYMENT)
    # Failed / Unhealthy: the AI analysis job joins here once AIService exists (Sprint 5).


def _record(
    db: Session,
    deployment: Deployment,
    from_status: DeploymentStatus | None,
    to_status: DeploymentStatus,
    *,
    actor: Actor,
    source: EventSource,
    details: Mapping[str, Any],
) -> None:
    deployment_repository.add_event(
        db,
        deployment.workspace_id,
        DeploymentEvent(
            workspace_id=deployment.workspace_id,
            deployment_id=deployment.id,
            from_status=from_status.value if from_status else None,
            to_status=to_status.value,
            actor_id=actor.user_id,
            source=source.value,
            details=dict(details),
        ),
    )
    record_audit(
        db,
        actor,
        f"deployment.{to_status.value}",
        _target(deployment),
        {
            "from_status": from_status.value if from_status else None,
            "to_status": to_status.value,
            "source": source.value,
            **details,
        },
    )
    _follow_up(db, deployment, to_status)


def transition(
    db: Session,
    deployment: Deployment,
    to_status: DeploymentStatus,
    *,
    actor: Actor,
    source: EventSource,
    details: Mapping[str, Any] | None = None,
    error_code: DeploymentErrorCode | None = None,
    error_summary: str | None = None,
    now: datetime | None = None,
) -> None:
    """Move ``deployment`` to ``to_status`` or raise ``InvalidTransitionError`` (409).

    ``error_code`` is required for Failed and refused for anything else.
    """
    from_status = DeploymentStatus(deployment.status)
    if to_status not in ALLOWED_TRANSITIONS[from_status]:
        raise InvalidTransitionError(
            details={"from_status": from_status.value, "to_status": to_status.value}
        )
    if (to_status is S.FAILED) != (error_code is not None):
        raise ValueError("error_code is required for failed and only for failed")

    now = now or datetime.now(UTC)
    deployment.status = to_status.value
    if to_status is S.DEPLOYING:
        deployment.dispatched_at = now
    if to_status in TERMINAL_STATUSES:
        deployment.finished_at = now
    if error_code is not None:
        deployment.error_code = error_code.value
        deployment.error_summary = error_summary
    db.flush()

    event_details = dict(details or {})
    if error_code is not None:
        event_details["error_code"] = error_code.value
    _record(
        db, deployment, from_status, to_status, actor=actor, source=source, details=event_details
    )


def create_deployment(
    db: Session,
    *,
    release: Release,
    environment: Environment,
    status: DeploymentStatus,
    actor: Actor,
    source: EventSource,
    reason: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> Deployment:
    """Insert a deployment born in ``status`` (Queued or Awaiting approval), with the
    environment's policy frozen onto it, its creation event, audit entry and follow-up job.

    A second active deployment in the environment is refused by the partial unique index:
    ``EnvironmentBusyError`` (409). Never commits.
    """
    if status not in INITIAL_STATUSES:
        raise ValueError("a deployment starts in queued or awaiting_approval")
    if release.workspace_id != environment.workspace_id:
        raise ValueError("release and environment are in different workspaces")
    deployment = Deployment(
        id=uuid.uuid4(),
        workspace_id=release.workspace_id,
        release_id=release.id,
        environment_id=environment.id,
        operation_type=OperationType.DEPLOY.value,
        status=status.value,
        requested_by=actor.user_id,
        policy_snapshot=dict(environment.policy),
        base_deployment_id=environment.current_deployment_id,
        reason=reason,
    )
    try:
        with db.begin_nested():
            deployment_repository.add(db, deployment.workspace_id, deployment)
    except IntegrityError as exc:
        if ONE_ACTIVE_PER_ENVIRONMENT in str(exc.orig):
            raise EnvironmentBusyError() from None
        raise
    _record(
        db,
        deployment,
        None,
        status,
        actor=actor,
        source=source,
        details={
            "release_id": str(release.id),
            "version": release.version,
            "environment_id": str(environment.id),
            **(details or {}),
        },
    )
    return deployment
