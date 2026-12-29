"""Approval decisions and the approvals inbox (guide §8.3, ADR-0003).

A decision reads the policy frozen onto the deployment (``policy_snapshot``), never the
environment's current one. Deciding is one transaction: the decision row, the audit entry and,
when the decision ends the wait, the transition to Queued (which inserts the dispatch job) or to
Rejected. If the environment turns out to be busy the whole transaction is undone, decision
included.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, ForbiddenError, UnprocessableError
from app.core.permissions import Capability
from app.models import ApprovalDecision, Deployment
from app.models.deployments import ONE_ACTIVE_PER_ENVIRONMENT, ONE_DECISION_PER_REVIEWER
from app.models.enums import (
    ApplicationStatus,
    ApprovalDecisionType,
    DeploymentStatus,
    EnvironmentType,
    EventSource,
    OperationType,
)
from app.repositories import applications as application_repository
from app.repositories import approvals as approval_repository
from app.repositories import deployments as deployment_repository
from app.repositories import environments as environment_repository
from app.repositories.approvals import PendingRow
from app.schemas.approvals import ApprovalItem, DecisionCreate, PromotionEvidence
from app.schemas.environments import EnvironmentPolicy
from app.services import deployment_service, workspace_service
from app.services.application_service import ApplicationArchivedError
from app.services.audit import AuditTarget, record_audit
from app.services.auth_service import Principal
from app.services.authz import ensure_can, ensure_still_can, found


class SelfApprovalBlockedError(ForbiddenError):
    code = "self_approval_blocked"
    message = "The workspace doesn't let you approve a deployment you requested."


class ApprovalExpiredError(ConflictError):
    code = "approval_expired"
    message = "This approval request has expired."


class ApprovalStaleError(ConflictError):
    code = "approval_stale"
    message = "The environment changed since this request was made; request the deployment again."


class AlreadyDecidedError(ConflictError):
    code = "already_decided"
    message = "You have already decided on this request."


class NotAwaitingApprovalError(ConflictError):
    code = "not_awaiting_approval"
    message = "The deployment isn't waiting for approval."


class CommentRequiredError(UnprocessableError):
    code = "comment_required"
    message = "The environment's policy requires a comment with the decision."


def decide(
    db: Session,
    principal: Principal,
    deployment_id: uuid.UUID,
    body: DecisionCreate,
    *,
    now: datetime | None = None,
) -> tuple[ApprovalDecision, Deployment]:
    """Record the caller's decision on an Awaiting-approval deployment.

    Checked in this order: role (403), the deployment exists in the workspace (404), the caller
    is still an active member whose current role may decide (403; their membership stays locked
    until the commit, so a removal or role change waits), expired
    (409), not awaiting (409), the application archived since the request (409
    ``application_archived``), stale (409), self-approval under ``block_self_approval`` (403;
    rejecting your own request is allowed), a required comment (422), a second decision by the
    same reviewer (409), then the write. A busy environment (409) undoes everything.
    """
    ensure_can(principal, Capability.DECIDE_APPROVALS)
    workspace_id = principal.workspace_id
    now = now or datetime.now(UTC)
    deployment = found(deployment_repository.get_for_update(db, workspace_id, deployment_id))
    ensure_still_can(db, principal, Capability.DECIDE_APPROVALS)
    status = DeploymentStatus(deployment.status)
    if status is DeploymentStatus.EXPIRED or (
        status is DeploymentStatus.AWAITING_APPROVAL
        and deployment.approval_expires_at is not None
        and deployment.approval_expires_at <= now
    ):
        raise ApprovalExpiredError()
    if status is not DeploymentStatus.AWAITING_APPROVAL:
        raise NotAwaitingApprovalError(details={"status": status.value})
    environment = found(environment_repository.get(db, workspace_id, deployment.environment_id))
    application = found(application_repository.get(db, workspace_id, environment.application_id))
    if application.status == ApplicationStatus.ARCHIVED.value:
        raise ApplicationArchivedError()
    if environment.current_deployment_id != deployment.base_deployment_id:
        raise ApprovalStaleError()
    approving = body.decision is ApprovalDecisionType.APPROVE
    if (
        approving
        and deployment.requested_by == principal.user_id
        and workspace_service.settings_for(db, workspace_id).block_self_approval
    ):
        raise SelfApprovalBlockedError()
    policy = EnvironmentPolicy.model_validate(deployment.policy_snapshot)
    comment = body.comment or None
    if policy.require_comment and comment is None:
        raise CommentRequiredError()
    if approval_repository.has_decided(db, workspace_id, deployment.id, principal.user_id):
        raise AlreadyDecidedError()

    decision = ApprovalDecision(
        workspace_id=workspace_id,
        deployment_id=deployment.id,
        reviewer_id=principal.user_id,
        decision=body.decision.value,
        comment=comment,
    )
    try:
        with db.begin_nested():
            approval_repository.add_decision(db, workspace_id, decision)
            record_audit(
                db,
                principal.actor,
                "deployment.approval_decided",
                AuditTarget("deployment", deployment.id),
                {
                    "decision_id": str(decision.id),
                    "decision": body.decision.value,
                    "has_comment": comment is not None,
                },
            )
            if not approving:
                deployment_service.transition(
                    db,
                    deployment,
                    DeploymentStatus.REJECTED,
                    actor=principal.actor,
                    source=EventSource.USER,
                    details={"decision_id": str(decision.id)},
                    now=now,
                )
            elif (
                approval_repository.count_approvals(db, workspace_id, deployment.id)
                >= policy.min_approvals
            ):
                deployment_service.transition(
                    db,
                    deployment,
                    DeploymentStatus.QUEUED,
                    actor=principal.actor,
                    source=EventSource.USER,
                    details={"decision_id": str(decision.id)},
                    now=now,
                )
    except IntegrityError as exc:
        reason = str(exc.orig)
        if ONE_DECISION_PER_REVIEWER in reason:
            raise AlreadyDecidedError() from None
        if ONE_ACTIVE_PER_ENVIRONMENT in reason:
            raise deployment_service.EnvironmentBusyError() from None
        raise
    db.commit()
    db.refresh(decision)
    db.refresh(deployment)
    return decision, deployment


def _item(db: Session, workspace_id: uuid.UUID, row: PendingRow) -> ApprovalItem:
    deployment = row.deployment
    policy = EnvironmentPolicy.model_validate(deployment.policy_snapshot)
    promotion = None
    # Promotion doesn't apply to a rollback (its snapshot still carries the policy's field).
    if (
        policy.promote_from_environment_id is not None
        and deployment.operation_type != OperationType.ROLLBACK.value
    ):
        evidence = approval_repository.promotion_evidence(
            db, workspace_id, deployment.release_id, policy.promote_from_environment_id
        )
        if evidence is not None:
            promotion = PromotionEvidence(
                environment_id=evidence.environment_id,
                deployment_id=evidence.id,
                finished_at=evidence.finished_at,
            )
    if deployment.approval_expires_at is None:  # impossible while Awaiting approval
        raise LookupError("awaiting deployment without its expiry")
    return ApprovalItem(
        deployment_id=deployment.id,
        release_id=deployment.release_id,
        release_version=row.release_version,
        commit_sha=row.commit_sha,
        image_digest=row.image_digest,
        application_id=row.application_id,
        application_name=row.application_name,
        environment_id=deployment.environment_id,
        environment_type=EnvironmentType(row.environment_type),
        requested_by=deployment.requested_by,
        requested_by_name=row.requester_name,
        created_at=deployment.created_at,
        approval_expires_at=deployment.approval_expires_at,
        min_approvals=policy.min_approvals,
        approvals=row.approvals,
        reason=deployment.reason,
        promotion=promotion,
    )


def list_pending(
    db: Session,
    principal: Principal,
    *,
    page: int,
    page_size: int,
    now: datetime | None = None,
) -> tuple[list[ApprovalItem], int]:
    """The requests waiting for a decision (not yet expired), oldest first."""
    ensure_can(principal, Capability.VIEW)
    rows, total = approval_repository.list_pending(
        db,
        principal.workspace_id,
        now=now or datetime.now(UTC),
        offset=(page - 1) * page_size,
        limit=page_size,
    )
    return [_item(db, principal.workspace_id, row) for row in rows], total
