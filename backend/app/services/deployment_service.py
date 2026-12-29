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
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ConflictError, ForbiddenError, UnprocessableError
from app.core.logging import get_logger
from app.core.permissions import Capability, Role
from app.models import (
    Application,
    Deployment,
    DeploymentEvent,
    Environment,
    Integration,
    Release,
)
from app.models.deployments import ONE_ACTIVE_PER_ENVIRONMENT
from app.models.enums import (
    ApplicationStatus,
    DeploymentErrorCode,
    DeploymentStatus,
    EventSource,
    JobStatus,
    OperationType,
)
from app.repositories import applications as application_repository
from app.repositories import deployments as deployment_repository
from app.repositories import environments as environment_repository
from app.repositories import integrations as integration_repository
from app.repositories import jobs as job_repository
from app.repositories import releases as release_repository
from app.repositories.deployments import DeploymentFilter as DeploymentFilter  # re-exported
from app.repositories.deployments import DeploymentRow as DeploymentRow  # re-exported for routes
from app.schemas.deployments import DeploymentCreate, DeploymentItem, DeploymentOut
from app.schemas.environments import EnvironmentPolicy
from app.schemas.jobs import DeploymentJobPayload, JobKind
from app.services.application_service import ApplicationArchivedError
from app.services.audit import Actor, AuditTarget, record_audit
from app.services.auth_service import Principal
from app.services.authz import ensure_can, ensure_still_can, found
from app.services.jobs import enqueue

logger = get_logger(__name__)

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


class EnvironmentMismatchError(UnprocessableError):
    code = "environment_mismatch"
    message = "The environment belongs to another application than the release."


class PromotionRequiredError(UnprocessableError):
    code = "promotion_required"
    message = "The release needs a succeeded deployment in the environment it promotes from."


class NothingToRollBackError(UnprocessableError):
    code = "nothing_to_roll_back"
    message = "The environment has no current deployment to roll back."


class RollbackPendingError(ConflictError):
    code = "rollback_pending"
    message = "A rollback of this environment is already waiting for approval."


class RollbackTargetIneligibleError(UnprocessableError):
    code = "rollback_target_ineligible"
    message = "The release can't be rolled back to in this environment."


class IdempotencyKeyReusedError(UnprocessableError):
    code = "idempotency_key_reused"
    message = "The Idempotency-Key was already used for a different request."


class NotCancellableError(ConflictError):
    code = "not_cancellable"
    message = "The deployment can no longer be cancelled."


class NotRequesterError(ForbiddenError):
    """A Developer cancelling a request that isn't theirs: only the requester or an Admin may."""

    code = "not_requester"
    message = "Only the requester or an Admin can cancel this deployment."


class _IdempotencyRaceError(Exception):
    """Two first requests with one key met: the other one committed first (internal)."""


IDEMPOTENCY_INDEX = "uq_deployments_workspace_id_idempotency_key"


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
    elif status in (S.FAILED, S.UNHEALTHY) and _ai_enabled():
        # Read-only explanation; the deployment never waits on it (ai.md).
        _job(db, deployment, JobKind.AI_ANALYSIS)


def _ai_enabled() -> bool:
    return get_settings().ai_enabled


_FINISHED = frozenset({S.SUCCEEDED, S.FAILED, S.UNHEALTHY})


def audit_action(from_status: DeploymentStatus | None, to_status: DeploymentStatus) -> str:
    """The audit action of a transition: the one place that maps states to lifecycle events
    (requested, approved, rejected, cancelled, expired, dispatched, verifying, finished).
    """
    if from_status is None:
        return "deployment.requested"
    if to_status is S.QUEUED and from_status is S.AWAITING_APPROVAL:
        return "deployment.approved"
    if to_status is S.DEPLOYING:
        return "deployment.dispatched"
    if to_status in _FINISHED:
        return "deployment.finished"
    # rejected, cancelled, expired, verifying
    return f"deployment.{to_status.value}"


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
        audit_action(from_status, to_status),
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

    if to_status is S.VERIFYING:
        # Lock the environment before the status change reaches the active-deployment index:
        # a rollback locks the environment and then inserts, so the other order could deadlock.
        environment_repository.lock(db, deployment.workspace_id, deployment.environment_id)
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
    approval_expires_at: datetime | None = None,
    idempotency_key: str | None = None,
    operation_type: OperationType = OperationType.DEPLOY,
    rollback_of_deployment_id: uuid.UUID | None = None,
) -> Deployment:
    """Insert a deployment born in ``status`` (Queued or Awaiting approval), with the
    environment's policy frozen onto it, its creation event, audit entry and follow-up job.
    ``approval_expires_at`` is required for Awaiting approval and refused for anything else.
    A rollback (``operation_type`` rollback) names the deployment it replaces and a deploy never
    does (the database CHECK, stated here as a ``ValueError``).

    A second active deployment in the environment is refused by the partial unique index:
    ``EnvironmentBusyError`` (409); a key already stored for the workspace raises
    ``_IdempotencyRaceError`` (the caller re-reads it). Never commits.
    """
    if status not in INITIAL_STATUSES:
        raise ValueError("a deployment starts in queued or awaiting_approval")
    if (status is S.AWAITING_APPROVAL) != (approval_expires_at is not None):
        raise ValueError("approval_expires_at is required for awaiting_approval and only for it")
    if release.workspace_id != environment.workspace_id:
        raise ValueError("release and environment are in different workspaces")
    if (operation_type is OperationType.ROLLBACK) != (rollback_of_deployment_id is not None):
        raise ValueError("rollback_of_deployment_id is required for a rollback and only for it")
    deployment = Deployment(
        id=uuid.uuid4(),
        workspace_id=release.workspace_id,
        release_id=release.id,
        environment_id=environment.id,
        operation_type=operation_type.value,
        rollback_of_deployment_id=rollback_of_deployment_id,
        status=status.value,
        requested_by=actor.user_id,
        # Frozen whole, defaults included, so a later default can't change a pending request.
        policy_snapshot=EnvironmentPolicy.model_validate(environment.policy).model_dump(
            mode="json"
        ),
        base_deployment_id=environment.current_deployment_id,
        approval_expires_at=approval_expires_at,
        reason=reason,
        idempotency_key=idempotency_key,
    )
    try:
        with db.begin_nested():
            deployment_repository.add(db, deployment.workspace_id, deployment)
    except IntegrityError as exc:
        if ONE_ACTIVE_PER_ENVIRONMENT in str(exc.orig):
            raise EnvironmentBusyError() from None
        if IDEMPOTENCY_INDEX in str(exc.orig):
            raise _IdempotencyRaceError() from None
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
            **(
                {"approval_expires_at": approval_expires_at.isoformat()}
                if approval_expires_at
                else {}
            ),
            **(
                {
                    "operation_type": operation_type.value,
                    "rollback_of_deployment_id": str(rollback_of_deployment_id),
                }
                if rollback_of_deployment_id is not None
                else {}
            ),
            **(details or {}),
        },
    )
    return deployment


# --- Dispatch (worker side, SCRUM-44) --------------------------------------------------------


def run_name(deployment_id: uuid.UUID) -> str:
    """The ``run-name`` deploy.yml gives its run: how webhooks and the reconcile sweep find the
    deployment a run belongs to.
    """
    return f"deploy-{deployment_id}"


@dataclass(frozen=True, slots=True)
class DispatchTarget:
    """Everything the dispatch call needs, read in one short transaction before the HTTP call."""

    deployment_id: uuid.UUID
    installation_id: int
    owner: str
    repo: str
    workflow_path: str
    workflow_file: str
    ref: str
    inputs: Mapping[str, str]
    created_at: datetime


def _in_installation(integration: Integration, application: Application) -> bool:
    """The installation token reaches its own account's repositories, and an installation linked
    by this workspace's Admin must never be pointed at another owner's repository: GitHub calls
    go only to the installation's own account.
    """
    login = (integration.account_login or "").casefold()
    return bool(login) and login == application.repository_owner.casefold()


class DispatchImpossibleError(Exception):
    """A queued deployment that can't be dispatched however often we retry."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def prepare_dispatch(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID
) -> DispatchTarget | None:
    """What to dispatch, or ``None`` when the deployment is no longer Queued (already dispatched
    by an earlier attempt, or cancelled). Raises ``DispatchImpossibleError`` when the workspace
    has no active GitHub installation, or the repository isn't in the installation's account.

    The inputs are exactly the four deploy.yml accepts, built from stored rows only.
    """
    deployment = deployment_repository.get(db, workspace_id, deployment_id)
    if deployment is None or deployment.status != S.QUEUED.value:
        return None
    integration = integration_repository.get_active_github(db, workspace_id)
    if integration is None:
        raise DispatchImpossibleError("no_active_github_integration")
    release = release_repository.get(db, workspace_id, deployment.release_id)
    environment = environment_repository.get(db, workspace_id, deployment.environment_id)
    if release is None or environment is None:  # impossible: composite FKs
        raise LookupError("deployment without its release or environment")
    application = application_repository.get(db, workspace_id, release.application_id)
    if application is None:
        raise LookupError("release without its application")
    if not _in_installation(integration, application):
        raise DispatchImpossibleError("repository_not_in_installation")
    if application.repository_id is None:
        # Webhooks match runs by repository id: without it no result would ever arrive.
        raise DispatchImpossibleError("repository_id_missing")
    return DispatchTarget(
        deployment_id=deployment.id,
        installation_id=integration.installation_id,
        owner=application.repository_owner,
        repo=application.repository_name,
        workflow_path=application.deploy_workflow_path,
        workflow_file=PurePosixPath(application.deploy_workflow_path).name,
        ref=application.default_branch,
        inputs={
            "release_id": str(release.id),
            "image_digest": release.image_digest,
            "environment": environment.environment_type,
            "deployment_id": str(deployment.id),
        },
        created_at=deployment.created_at,
    )


def record_dispatch(
    db: Session,
    workspace_id: uuid.UUID,
    deployment_id: uuid.UUID,
    *,
    workflow_run_id: int,
    workflow_url: str,
    now: datetime,
) -> bool:
    """Queued → Deploying with the run's id and URL. ``False`` (and nothing written) when the
    deployment left Queued meanwhile. Never commits.
    """
    deployment = deployment_repository.get_for_update(db, workspace_id, deployment_id)
    if deployment is None or deployment.status != S.QUEUED.value:
        logger.warning(
            "dispatched run for a deployment no longer queued",
            deployment_id=str(deployment_id),
            workflow_run_id=workflow_run_id,
        )
        return False
    deployment.workflow_run_id = workflow_run_id
    deployment.workflow_url = workflow_url
    transition(
        db,
        deployment,
        S.DEPLOYING,
        actor=Actor.system(workspace_id),
        source=EventSource.WORKER,
        details={"workflow_run_id": workflow_run_id},
        now=now,
    )
    return True


def fail_dispatch(
    db: Session,
    workspace_id: uuid.UUID,
    deployment_id: uuid.UUID,
    *,
    reason: str,
    now: datetime | None = None,
) -> bool:
    """Queued → Failed (``dispatch_failed``). ``False`` when it already left Queued. Never
    commits.
    """
    deployment = deployment_repository.get_for_update(db, workspace_id, deployment_id)
    if deployment is None or deployment.status != S.QUEUED.value:
        return False
    transition(
        db,
        deployment,
        S.FAILED,
        actor=Actor.system(workspace_id),
        source=EventSource.WORKER,
        details={"reason": reason},
        error_code=DeploymentErrorCode.DISPATCH_FAILED,
        error_summary=f"The deploy workflow could not be dispatched ({reason}).",
        now=now,
    )
    logger.warning("dispatch failed", deployment_id=str(deployment_id), reason=reason)
    return True


# How far before the deployment's creation a retried dispatch looks for its run (clock skew).
RUN_SEARCH_SKEW = timedelta(minutes=2)


# --- Run results (webhook and reconcile, SCRUM-45/47) -----------------------------------------

# GitHub conclusions with their own error code; every other non-success one is ``run_failed``.
_CONCLUSION_ERRORS: Mapping[str, DeploymentErrorCode] = MappingProxyType(
    {"cancelled": DeploymentErrorCode.RUN_CANCELLED}
)
_KNOWN_CONCLUSIONS = frozenset(
    {
        "success",
        "failure",
        "cancelled",
        "timed_out",
        "action_required",
        "neutral",
        "skipped",
        "stale",
        "startup_failure",
    }
)


def apply_run_result(
    db: Session,
    deployment: Deployment,
    conclusion: str | None,
    *,
    source: EventSource,
    now: datetime | None = None,
) -> None:
    """A finished run moves a Deploying deployment on: ``success`` → Verifying; ``cancelled`` →
    Failed (``run_cancelled``); anything else → Failed (``run_failed``). The caller holds the
    row lock and has checked the run belongs to this deployment.
    """
    actor = Actor.system(deployment.workspace_id)
    # Only known values reach the event and audit rows (the payload is GitHub's, but bounded).
    shown = conclusion if conclusion in _KNOWN_CONCLUSIONS else "unknown"
    details = {"conclusion": shown, "workflow_run_id": deployment.workflow_run_id}
    if conclusion == "success":
        transition(
            db, deployment, S.VERIFYING, actor=actor, source=source, details=details, now=now
        )
        return
    transition(
        db,
        deployment,
        S.FAILED,
        actor=actor,
        source=source,
        details=details,
        error_code=_CONCLUSION_ERRORS.get(shown, DeploymentErrorCode.RUN_FAILED),
        error_summary=f"The deploy run finished with conclusion '{shown}'.",
        now=now,
    )


# --- Reconcile (worker side, SCRUM-47) --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RunLookup:
    """Which run to read from the API for a Deploying deployment."""

    installation_id: int
    owner: str
    repo: str
    workflow_run_id: int


def reconcile_lookup(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID
) -> RunLookup | None:
    """The run to read, or ``None`` when the deployment is no longer Deploying (a webhook won
    the race) or the workspace has no active installation to read it with.
    """
    deployment = deployment_repository.get(db, workspace_id, deployment_id)
    if (
        deployment is None
        or deployment.status != S.DEPLOYING.value
        or deployment.workflow_run_id is None
    ):
        return None
    integration = integration_repository.get_active_github(db, workspace_id)
    release = release_repository.get(db, workspace_id, deployment.release_id)
    application = (
        application_repository.get(db, workspace_id, release.application_id) if release else None
    )
    if integration is None or application is None or not _in_installation(integration, application):
        # The deploy timeout sweep ends it if this lasts (no GitHub access needed).
        logger.warning(
            "reconcile skipped: no usable installation", deployment_id=str(deployment_id)
        )
        return None
    return RunLookup(
        installation_id=integration.installation_id,
        owner=application.repository_owner,
        repo=application.repository_name,
        workflow_run_id=deployment.workflow_run_id,
    )


def reconcile(
    db: Session,
    workspace_id: uuid.UUID,
    deployment_id: uuid.UUID,
    *,
    run_found: bool,
    run_status: str | None,
    conclusion: str | None,
    now: datetime,
    dispatch_timeout: timedelta,
) -> str:
    """Apply what the API said about the run (under the row lock). Returns the outcome:
    ``applied`` (the run had finished: same result as its webhook), ``run_not_found``,
    ``waiting`` (still running, or not found but within the timeout) or ``skipped``.
    Never commits.
    """
    deployment = deployment_repository.get_for_update(db, workspace_id, deployment_id)
    if deployment is None or deployment.status != S.DEPLOYING.value:
        return "skipped"
    if run_found:
        if run_status != "completed":
            return "waiting"
        apply_run_result(db, deployment, conclusion, source=EventSource.WORKER, now=now)
        return "applied"
    dispatched_at = deployment.dispatched_at or deployment.created_at
    if now - dispatched_at < dispatch_timeout:
        return "waiting"
    transition(
        db,
        deployment,
        S.FAILED,
        actor=Actor.system(workspace_id),
        source=EventSource.WORKER,
        details={"workflow_run_id": deployment.workflow_run_id},
        error_code=DeploymentErrorCode.RUN_NOT_FOUND,
        error_summary="GitHub has no record of the dispatched run.",
        now=now,
    )
    return "run_not_found"


# --- Requests and auto-deploy (SCRUM-46) -------------------------------------------------------


def _replay(
    db: Session, principal: Principal, body: DeploymentCreate, key: str
) -> Deployment | None:
    """The deployment an ``Idempotency-Key`` already created in this workspace, if the new
    request is the same one by the same caller; 422 ``idempotency_key_reused`` when it isn't."""
    existing = deployment_repository.get_by_idempotency_key(db, principal.workspace_id, key)
    if existing is None:
        return None
    if (
        existing.release_id != body.release_id
        or existing.environment_id != body.environment_id
        or existing.reason != body.reason
        or existing.requested_by != principal.user_id
    ):
        raise IdempotencyKeyReusedError()
    return existing


def request_deployment(
    db: Session,
    principal: Principal,
    body: DeploymentCreate,
    *,
    idempotency_key: str | None = None,
) -> Deployment:
    """``POST /deployments``: an Admin or Developer asks to deploy a release to an environment
    of its application. Created Queued (with its dispatch job) when the policy allows it now, or
    Awaiting approval (expiring after the policy's ``approval_ttl_hours``, no job) when the
    policy requires approval.

    404 for another workspace's release or environment; 422 for an environment of another
    application or missing promotion evidence; 409 for an archived application or a busy
    environment.

    With an ``idempotency_key`` the same request by the same caller returns the deployment it
    created and writes nothing (also when two first requests race); the key with another
    release, environment, reason or caller is 422 ``idempotency_key_reused``.

    Unless it is such a replay, the caller's membership is read again and held first: 403
    ``forbidden``, nothing written, when they lost the right while the request ran.
    """
    ensure_can(principal, Capability.REQUEST_DEPLOYMENTS)
    workspace_id = principal.workspace_id
    if idempotency_key is not None:
        replayed = _replay(db, principal, body, idempotency_key)
        if replayed is not None:
            return replayed
    # Before the policy and the archived flag are read: this can wait for a membership change, and
    # what was read before the wait may have changed since.
    ensure_still_can(db, principal, Capability.REQUEST_DEPLOYMENTS)
    release = found(release_repository.get(db, workspace_id, body.release_id))
    environment = found(environment_repository.get(db, workspace_id, body.environment_id))
    if environment.application_id != release.application_id:
        raise EnvironmentMismatchError()
    application = found(application_repository.get(db, workspace_id, release.application_id))
    if application.status == ApplicationStatus.ARCHIVED.value:
        raise ApplicationArchivedError()
    policy = EnvironmentPolicy.model_validate(environment.policy)
    promote_from = policy.promote_from_environment_id
    if promote_from is not None and not deployment_repository.has_succeeded(
        db, workspace_id, release.id, promote_from
    ):
        raise PromotionRequiredError(details={"promote_from_environment_id": str(promote_from)})
    gated = policy.requires_approval
    try:
        deployment = create_deployment(
            db,
            release=release,
            environment=environment,
            status=S.AWAITING_APPROVAL if gated else S.QUEUED,
            actor=principal.actor,
            source=EventSource.USER,
            reason=body.reason,
            approval_expires_at=(
                datetime.now(UTC) + timedelta(hours=policy.approval_ttl_hours) if gated else None
            ),
            idempotency_key=idempotency_key,
        )
    except _IdempotencyRaceError:
        # The other request with this key committed first (a unique violation waits for it, so
        # the re-read sees it): answer with its deployment, or 422 when it was another request.
        winner = (
            _replay(db, principal, body, idempotency_key) if idempotency_key is not None else None
        )
        if winner is None:  # not reachable under READ COMMITTED; never a bare 500
            raise IdempotencyKeyReusedError() from None
        return winner
    except EnvironmentBusyError:
        # Postgres reports whichever unique index it checks first, and a racing winner with this
        # key (same environment) usually trips the active-deployment index, so re-read by key.
        # Anything but the same request is the busy environment it reported.
        if idempotency_key is None:
            raise
        try:
            winner = _replay(db, principal, body, idempotency_key)
        except IdempotencyKeyReusedError:
            winner = None
        if winner is None:
            raise
        return winner
    db.commit()
    db.refresh(deployment)
    return deployment


def auto_deploy_for_release(db: Session, release: Release) -> list[Deployment]:
    """Queue a deployment of a newly registered release to each environment whose policy says
    ``auto_deploy_on_release`` (development by default), in the registration's transaction.

    Environments that also need approval or promotion evidence are skipped (a brand new release
    can't have any). A busy environment is skipped with an audit entry, and the release still
    registers. Never commits.
    """
    created: list[Deployment] = []
    actor = Actor.system(release.workspace_id)
    environments = environment_repository.list_for_application(
        db, release.workspace_id, release.application_id
    )
    for environment in environments:
        policy = EnvironmentPolicy.model_validate(environment.policy)
        if not policy.auto_deploy_on_release:
            continue
        if policy.requires_approval or policy.promote_from_environment_id is not None:
            logger.info(
                "auto-deploy skipped: the policy needs approval or promotion",
                environment_id=str(environment.id),
            )
            continue
        try:
            created.append(
                create_deployment(
                    db,
                    release=release,
                    environment=environment,
                    status=S.QUEUED,
                    actor=actor,
                    source=EventSource.POLICY,
                    details={"trigger": "auto_deploy_on_release"},
                )
            )
        except EnvironmentBusyError:
            record_audit(
                db,
                actor,
                "deployment.auto_deploy_skipped",
                AuditTarget("environment", environment.id),
                {
                    "release_id": str(release.id),
                    "version": release.version,
                    "reason": "environment_busy",
                },
            )
    return created


def finish_verification(
    db: Session,
    deployment: Deployment,
    *,
    healthy: bool,
    details: Mapping[str, Any],
    now: datetime,
) -> None:
    """Verifying → Succeeded (``healthy``) or Unhealthy. The caller holds the deployment's row
    lock and has checked it is Verifying (``transition`` refuses anything else). Never commits.
    """
    transition(
        db,
        deployment,
        S.SUCCEEDED if healthy else S.UNHEALTHY,
        actor=Actor.system(deployment.workspace_id),
        source=EventSource.WORKER,
        details=details,
        now=now,
    )


def fail_verification(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID, *, now: datetime
) -> bool:
    """Verifying → Unhealthy (``verification_error``): the dead hook of the verify job, so a
    verification that can't run never leaves the environment's deployment Verifying for good.
    ``False`` when the deployment isn't Verifying any more. Never commits.
    """
    deployment = deployment_repository.get_for_update(db, workspace_id, deployment_id)
    if deployment is None or deployment.status != S.VERIFYING.value:
        return False
    finish_verification(
        db, deployment, healthy=False, details={"reason": "verification_error"}, now=now
    )
    return True


def fail_overdue(
    db: Session,
    workspace_id: uuid.UUID,
    deployment_id: uuid.UUID,
    *,
    now: datetime,
    deploy_timeout: timedelta,
) -> bool:
    """Deploying → Failed (``run_failed``, reason ``deploy_timeout``) once the run has had no
    result for ``deploy_timeout`` since its dispatch. The last owner of Deploying: it needs no
    GitHub access, so a disconnected or suspended installation can't block the environment for
    good (guide §8: every non-terminal state has a timeout). Never commits.
    """
    deployment = deployment_repository.get_for_update(db, workspace_id, deployment_id)
    if deployment is None or deployment.status != S.DEPLOYING.value:
        return False
    started = deployment.dispatched_at or deployment.created_at
    if now - started < deploy_timeout:
        return False
    transition(
        db,
        deployment,
        S.FAILED,
        actor=Actor.system(workspace_id),
        source=EventSource.WORKER,
        details={"reason": "deploy_timeout", "workflow_run_id": deployment.workflow_run_id},
        error_code=DeploymentErrorCode.RUN_FAILED,
        error_summary="No run result arrived within the deploy timeout.",
        now=now,
    )
    logger.warning("deployment timed out in deploying", deployment_id=str(deployment_id))
    return True


def expire_approval(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID, *, now: datetime
) -> bool:
    """Awaiting approval → Expired once ``approval_expires_at`` has passed: the owner of the
    state's timeout (guide §8). ``False`` (and nothing written) when the deployment was decided,
    cancelled or expired meanwhile, or isn't due yet, so a repeated sweep is harmless. Never
    commits.
    """
    deployment = deployment_repository.get_for_update(db, workspace_id, deployment_id)
    if (
        deployment is None
        or deployment.status != S.AWAITING_APPROVAL.value
        or deployment.approval_expires_at is None
        or deployment.approval_expires_at > now
    ):
        return False
    transition(
        db,
        deployment,
        S.EXPIRED,
        actor=Actor.system(workspace_id),
        source=EventSource.WORKER,
        details={
            "reason": "approval_ttl",
            "approval_expires_at": deployment.approval_expires_at.isoformat(),
        },
        now=now,
    )
    logger.info("approval request expired", deployment_id=str(deployment_id))
    return True


def cancel_deployment(
    db: Session, principal: Principal, deployment_id: uuid.UUID, *, now: datetime | None = None
) -> Deployment:
    """``POST /deployments/{id}/cancel``: the requester or an Admin withdraws a request that
    hasn't reached GitHub: Awaiting approval (before its TTL), or Queued while its dispatch job
    hasn't started. Another Developer gets 403 ``not_requester`` (guide §8.1).

    Locks the deployment, then its dispatch job without waiting (``NOWAIT``: the worker's
    give-up path takes the two the other way round, so waiting could deadlock). A job that is
    running, has been tried or is locked by a worker may already have dispatched, so it is 409
    ``not_cancellable`` (``status`` ``dispatch_started``), as is any other status. 404 for
    another workspace's deployment.

    The caller's membership is read again, and held, once the deployment is locked: 403
    ``forbidden`` when they lost the right while the request ran, and "Admin" above means their
    role at that moment.
    """
    ensure_can(principal, Capability.REQUEST_DEPLOYMENTS)
    workspace_id = principal.workspace_id
    deployment = found(deployment_repository.get_for_update(db, workspace_id, deployment_id))
    role = ensure_still_can(db, principal, Capability.REQUEST_DEPLOYMENTS)
    status = DeploymentStatus(deployment.status)
    if status not in {S.AWAITING_APPROVAL, S.QUEUED}:
        raise NotCancellableError(details={"status": status.value})
    if role != Role.ADMIN and deployment.requested_by != principal.user_id:
        raise NotRequesterError()
    now = now or datetime.now(UTC)
    if (
        status is S.AWAITING_APPROVAL
        and deployment.approval_expires_at is not None
        and deployment.approval_expires_at <= now
    ):
        # Past its TTL: the expiry sweep owns it (Expired), as `decide` treats it.
        raise NotCancellableError(details={"status": S.EXPIRED.value})
    if status is S.QUEUED:
        try:
            job = job_repository.lock_dispatch_job(db, workspace_id, deployment.id)
        except job_repository.JobLockedError:
            raise NotCancellableError(details={"status": "dispatch_started"}) from None
        if job is not None and (job.status != JobStatus.PENDING.value or job.attempts > 0):
            raise NotCancellableError(details={"status": "dispatch_started"})
    transition(
        db,
        deployment,
        S.CANCELLED,
        actor=principal.actor,
        source=EventSource.USER,
        details={"cancelled_from": status.value},
    )
    db.commit()
    db.refresh(deployment)
    return deployment


# --- Reading (SCRUM-49): history, details and the timeline. Nothing here writes. ---

# Where each status sits along the state machine; every transition moves to a higher rank, so
# this orders the events of one transaction (they share ``now()``).
_STATUS_RANK: Mapping[str, int] = MappingProxyType(
    {
        S.AWAITING_APPROVAL.value: 0,
        S.QUEUED.value: 1,
        S.DEPLOYING.value: 2,
        S.VERIFYING.value: 3,
        **{status.value: 4 for status in TERMINAL_STATUSES},
    }
)


def check_range(created_from: datetime | None, created_to: datetime | None) -> None:
    """A date range with both ends must start before it ends (422 `invalid_date_range`)."""
    if created_from is not None and created_to is not None and created_from >= created_to:
        raise UnprocessableError("`from` must be before `to`.", code="invalid_date_range")


def deployment_item(row: DeploymentRow) -> DeploymentItem:
    """A row of the history as the API returns it."""
    return DeploymentItem.model_validate(
        {
            **DeploymentOut.model_validate(row.deployment).model_dump(),
            "application_id": row.application_id,
            "application_name": row.application_name,
            "environment_type": row.environment_type,
            "release_version": row.release_version,
            "requested_by_name": row.requested_by_name,
        }
    )


def list_deployments(
    db: Session,
    principal: Principal,
    filters: DeploymentFilter,
    *,
    page: int,
    page_size: int,
) -> tuple[list[DeploymentRow], int]:
    """The workspace's deployments, newest first, narrowed by `filters`. A filter on another
    workspace's resource or user gives an empty page.
    """
    ensure_can(principal, Capability.VIEW)
    check_range(filters.created_from, filters.created_to)
    return deployment_repository.list_page(
        db, principal.workspace_id, filters, offset=(page - 1) * page_size, limit=page_size
    )


def get_deployment(db: Session, principal: Principal, deployment_id: uuid.UUID) -> DeploymentRow:
    ensure_can(principal, Capability.VIEW)
    return found(deployment_repository.get_with_context(db, principal.workspace_id, deployment_id))


def list_events(
    db: Session, principal: Principal, deployment_id: uuid.UUID
) -> list[tuple[DeploymentEvent, str | None]]:
    """The deployment's timeline, oldest first; 404 for another workspace's deployment."""
    ensure_can(principal, Capability.VIEW)
    found(deployment_repository.get(db, principal.workspace_id, deployment_id))
    events = deployment_repository.list_events(db, principal.workspace_id, deployment_id)
    return sorted(events, key=lambda row: (row[0].created_at, _STATUS_RANK[row[0].to_status]))
