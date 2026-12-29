"""Rollbacks (guide §11.1, SCRUM-71): put an earlier, known-good release back into an
environment. A rollback is a **new** deployment (``operation_type=rollback``) created through
``deployment_service.create_deployment``; the deployment it replaces is never touched.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.core.permissions import Capability
from app.models import Deployment
from app.models.enums import ApplicationStatus, DeploymentStatus, EventSource, OperationType
from app.repositories import applications as application_repository
from app.repositories import deployments as deployment_repository
from app.repositories import environments as environment_repository
from app.repositories import releases as release_repository
from app.schemas.deployments import (
    RollbackCandidateOut,
    RollbackCandidatesOut,
    RollbackCreate,
    RollbackCurrentOut,
)
from app.schemas.environments import EnvironmentPolicy
from app.services.application_service import ApplicationArchivedError
from app.services.auth_service import Principal
from app.services.authz import ensure_can, ensure_still_can, found
from app.services.deployment_service import (
    EnvironmentMismatchError,
    NothingToRollBackError,
    RollbackPendingError,
    RollbackTargetIneligibleError,
    create_deployment,
)

CANDIDATE_LIMIT = 50


def request_rollback(db: Session, principal: Principal, body: RollbackCreate) -> Deployment:
    """``POST /rollbacks``: an Admin or Developer asks to put ``release_id`` back into the
    environment. Created Queued (with its dispatch job), or Awaiting approval (expiring after the
    policy's ``approval_ttl_hours``, no job) when the environment's ``rollback_requires_approval``
    is on; ``requires_approval`` and ``promote_from`` don't apply to a rollback.

    404 for another workspace's environment or release; 422 for a release of another
    application, no current deployment (``nothing_to_roll_back``) or an ineligible target
    (``rollback_target_ineligible``: ``details.reason`` is ``current`` or ``not_succeeded_here``);
    409 for an archived application, a busy environment (the partial unique index decides) or,
    when gated, a rollback of the environment already awaiting approval that can still be decided
    (``rollback_pending``, ``details.deployment_id`` names it).

    Once the environment is locked the caller's membership is read again and held: 403
    ``forbidden``, nothing written, when they lost the right while the request ran.
    """
    ensure_can(principal, Capability.INITIATE_ROLLBACKS)
    workspace_id = principal.workspace_id
    environment = found(environment_repository.get(db, workspace_id, body.environment_id))
    # ``current_deployment_id`` changes only under this row's lock, so what we read stays true.
    db.refresh(environment, with_for_update=True)
    ensure_still_can(db, principal, Capability.INITIATE_ROLLBACKS)
    release = found(release_repository.get(db, workspace_id, body.release_id))
    if environment.application_id != release.application_id:
        raise EnvironmentMismatchError()
    application = found(application_repository.get(db, workspace_id, release.application_id))
    if application.status == ApplicationStatus.ARCHIVED.value:
        raise ApplicationArchivedError()
    current_id = environment.current_deployment_id
    if current_id is None:
        raise NothingToRollBackError()
    current = found(deployment_repository.get(db, workspace_id, current_id))
    if current.release_id == release.id:
        raise RollbackTargetIneligibleError(details={"reason": "current"})
    if not deployment_repository.has_succeeded(db, workspace_id, release.id, environment.id):
        raise RollbackTargetIneligibleError(details={"reason": "not_succeeded_here"})
    policy = EnvironmentPolicy.model_validate(environment.policy)
    gated = policy.rollback_requires_approval
    now = datetime.now(UTC)
    if gated:
        # A double submit would otherwise leave two requests in the approvals inbox (the active
        # index only covers Queued, Deploying and Verifying). Only one that can still be decided
        # blocks: a stale or expired request must never hold an incident rollback back.
        pending = deployment_repository.decidable_rollback_id(
            db, workspace_id, environment.id, current_id, now
        )
        if pending is not None:
            raise RollbackPendingError(details={"deployment_id": str(pending)})
    deployment = create_deployment(
        db,
        release=release,
        environment=environment,
        status=DeploymentStatus.AWAITING_APPROVAL if gated else DeploymentStatus.QUEUED,
        actor=principal.actor,
        source=EventSource.USER,
        reason=body.reason,
        approval_expires_at=(now + timedelta(hours=policy.approval_ttl_hours) if gated else None),
        operation_type=OperationType.ROLLBACK,
        rollback_of_deployment_id=current_id,
    )
    db.commit()
    db.refresh(deployment)
    return deployment


def list_candidates(
    db: Session, principal: Principal, environment_id: uuid.UUID
) -> RollbackCandidatesOut:
    """``GET /environments/{id}/rollback-candidates`` (Viewer): the current deployment and the
    releases that succeeded in the environment, except the current one, newest success first.
    """
    ensure_can(principal, Capability.VIEW)
    workspace_id = principal.workspace_id
    environment = found(environment_repository.get(db, workspace_id, environment_id))
    current_out: RollbackCurrentOut | None = None
    exclude: uuid.UUID | None = None
    if environment.current_deployment_id is not None:
        current = deployment_repository.get(db, workspace_id, environment.current_deployment_id)
        current_release = (
            release_repository.get(db, workspace_id, current.release_id) if current else None
        )
        if current is not None and current_release is not None:
            exclude = current_release.id
            current_out = RollbackCurrentOut(
                deployment_id=current.id,
                release_id=current_release.id,
                version=current_release.version,
                image_digest=current_release.image_digest,
                status=DeploymentStatus(current.status),
            )
    rows = deployment_repository.rollback_candidates(
        db, workspace_id, environment.id, exclude, CANDIDATE_LIMIT
    )
    return RollbackCandidatesOut(
        environment_id=environment.id,
        current=current_out,
        items=[
            RollbackCandidateOut(
                release_id=row.release.id,
                version=row.release.version,
                image_digest=row.release.image_digest,
                commit_sha=row.release.commit_sha,
                last_succeeded_at=row.last_succeeded_at,
                deployment_id=row.deployment_id,
            )
            for row in rows
        ],
    )
