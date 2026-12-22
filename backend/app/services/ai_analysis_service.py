"""The ``ai_analysis`` job's data side (SCRUM-86): what to send to the model for a Failed or
Unhealthy deployment, and how to store the outcome.

Read-only towards the deployment: nothing here changes its status, events or audit entries (a
deployment never waits on AI). The only write is one ``ai_failure_reports`` row. Everything that
reaches the model is built here from stored rows or fetched by the worker, and goes through
``sanitize_log`` before it is a ``FailureEvidence``. Never a log, a URL or an exception text.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ConflictError
from app.core.permissions import Capability
from app.models.enums import AIFailureCategory, AISeverity, DeploymentStatus
from app.repositories import ai_reports as report_repository
from app.repositories import applications as application_repository
from app.repositories import deployments as deployment_repository
from app.repositories import health_checks as health_check_repository
from app.repositories import integrations as integration_repository
from app.repositories import jobs as job_repository
from app.repositories.ai_reports import ReportErrorCode
from app.schemas.ai import (
    AIAnalysisOut,
    AIReportOut,
    FailureAnalysis,
    PastFailure,
)
from app.schemas.jobs import DeploymentJobPayload, JobKind
from app.services.ai.prompts import ANALYSIS_VERSION, FailureEvidence
from app.services.ai.sanitizer import SanitizedLog, sanitize_log
from app.services.ai.service import AIResult
from app.services.audit import AuditTarget, record_audit
from app.services.auth_service import Principal
from app.services.authz import ensure_can, found
from app.services.jobs import enqueue

ANALYZABLE = frozenset({DeploymentStatus.FAILED.value, DeploymentStatus.UNHEALTHY.value})
_NO_ERROR = "unknown"
_DETAIL_KEYS = ("error_code", "reason", "conclusion")  # the only event details sent
_MAX_DETAIL = 80


@dataclass(frozen=True, slots=True)
class LogSource:
    """Where the worker fetches the failed job's log (never a URL or a token)."""

    installation_id: int
    repository_id: int
    run_id: int


@dataclass(frozen=True, slots=True)
class AnalysisRequest:
    application: str
    version: str
    environment: str
    operation_type: str
    failed_stage: str
    error_code: str
    # Evidence built from stored rows (health checks, events), already sanitized. ``None`` when
    # the log has to be fetched from GitHub (``log_source``) or nothing can be sent
    # (``unavailable``).
    logs: SanitizedLog | None = None
    log_source: LogSource | None = None
    unavailable: ReportErrorCode | None = None

    def evidence(self, logs: SanitizedLog) -> FailureEvidence:
        return FailureEvidence(
            application=self.application,
            version=self.version,
            environment=self.environment,
            operation_type=self.operation_type,
            failed_stage=self.failed_stage,
            error_code=self.error_code,
            logs=logs,
        )


def prepare_analysis(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID
) -> AnalysisRequest | None:
    """What to analyse, or ``None`` when the deployment is gone, not in this workspace or not
    Failed / Unhealthy (the job then does nothing)."""
    row = deployment_repository.get_with_context(db, workspace_id, deployment_id)
    if row is None:
        return None
    deployment = row.deployment
    if deployment.status not in ANALYZABLE:
        return None

    def request(
        stage: str,
        *,
        logs: SanitizedLog | None = None,
        log_source: LogSource | None = None,
        unavailable: ReportErrorCode | None = None,
    ) -> AnalysisRequest:
        return AnalysisRequest(
            application=row.application_name,
            version=row.release_version,
            environment=str(row.environment_type),
            operation_type=str(deployment.operation_type),
            failed_stage=stage,
            error_code=deployment.error_code or _NO_ERROR,
            logs=logs,
            log_source=log_source,
            unavailable=unavailable,
        )

    if deployment.status == DeploymentStatus.UNHEALTHY.value:
        return request("health_check", logs=_check_evidence(db, workspace_id, deployment_id))
    if deployment.workflow_run_id is None:
        # Failed before a run existed (dispatch refused, installation gone): the events say why.
        return request("dispatch", logs=_event_evidence(db, workspace_id, deployment_id))
    integration = integration_repository.get_active_github(db, workspace_id)
    application = application_repository.get(db, workspace_id, row.application_id)
    repository_id = application.repository_id if application is not None else None
    if integration is None or repository_id is None:
        return request("workflow_run", unavailable="logs_unavailable")
    return request(
        "workflow_run",
        log_source=LogSource(
            integration.installation_id, repository_id, deployment.workflow_run_id
        ),
    )


def _check_evidence(db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID) -> SanitizedLog:
    checks = health_check_repository.list_for_deployment(
        db, workspace_id, deployment_id, kind="verification"
    )
    lines = [
        " ".join(
            (
                check.checked_at.astimezone(UTC).strftime("%H:%M:%SZ"),
                f"outcome={check.outcome}",
                f"http_status={check.http_status}",
                f"reason={check.error_message or '-'}",
                f"latency_ms={check.response_time_ms}",
            )
        )
        for check in reversed(checks)  # oldest first
    ]
    return sanitize_log("\n".join(lines) or "no health checks were recorded")


def _event_evidence(db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID) -> SanitizedLog:
    lines = []
    for event, _actor in deployment_repository.list_events(db, workspace_id, deployment_id):
        details = event.details or {}
        shown = " ".join(
            f"{key}={str(details[key])[:_MAX_DETAIL]}" for key in _DETAIL_KEYS if key in details
        )
        lines.append(
            f"{event.created_at.astimezone(UTC):%H:%M:%SZ} {event.from_status or '-'} -> "
            f"{event.to_status} source={event.source} {shown}".rstrip()
        )
    return sanitize_log("\n".join(lines) or "no events were recorded")


def record_result(
    db: Session,
    workspace_id: uuid.UUID,
    deployment_id: uuid.UUID,
    result: AIResult[FailureAnalysis],
) -> None:
    """Store the model's answer: ``ok``, or ``unavailable`` with the reason the result carries."""
    code = None if result.value is not None else result.error_code
    report_repository.insert_report(
        db,
        workspace_id,
        deployment_id=deployment_id,
        provider=result.provider,
        model_id=result.model_id,
        analysis_version=result.version,
        analysis=result.value,
        error_code=code,  # type: ignore[arg-type]  # validated by insert_report
    )


def reported_since(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID, since: datetime | None
) -> bool:
    """Whether the deployment has a report written at or after ``since`` (the job's creation):
    an earlier attempt of the same job, cancelled at its lease after its write committed, already
    stored one. The job then neither asks the model again nor, once dead, stores an
    ``unavailable`` row on top of it. ``None`` (unknown) is never reported."""
    if since is None:
        return False
    row = report_repository.latest_for_deployment(db, workspace_id, deployment_id)
    return row is not None and row.created_at >= since


def record_unavailable(
    db: Session,
    workspace_id: uuid.UUID,
    deployment_id: uuid.UUID,
    *,
    provider: str,
    model_id: str,
    code: ReportErrorCode,
) -> None:
    """An ``unavailable`` report with no model answer (no log to send, or the job died)."""
    report_repository.insert_report(
        db,
        workspace_id,
        deployment_id=deployment_id,
        provider=provider,
        model_id=model_id,
        analysis_version=ANALYSIS_VERSION,
        analysis=None,
        error_code=code,
    )


# --- API side (SCRUM-87): read the newest report, ask for a new analysis ---------------------


class AIDisabledError(ConflictError):
    code = "ai_disabled"
    message = "The AI assistant is not configured on this server."


class AnalysisNotApplicableError(ConflictError):
    code = "analysis_not_applicable"
    message = "Only a Failed or Unhealthy deployment can be analyzed."


def _ai_enabled() -> bool:
    return get_settings().ai_enabled


def _job_prefix(deployment_id: uuid.UUID) -> str:
    # Matches the job `transition()` enqueues (`ai_analysis:<id>`) and every retry key below.
    return f"{JobKind.AI_ANALYSIS.value}:{deployment_id}"


def _view(db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID) -> AIAnalysisOut:
    row = report_repository.latest_for_deployment(db, workspace_id, deployment_id)
    return AIAnalysisOut(
        enabled=_ai_enabled(),
        in_progress=job_repository.has_open(
            db, workspace_id, JobKind.AI_ANALYSIS.value, _job_prefix(deployment_id)
        ),
        report=AIReportOut.from_row(row) if row is not None else None,
    )


def get_analysis(db: Session, principal: Principal, deployment_id: uuid.UUID) -> AIAnalysisOut:
    """The deployment's newest AI report and whether a new one is on its way (Viewer)."""
    ensure_can(principal, Capability.VIEW)
    found(deployment_repository.get(db, principal.workspace_id, deployment_id))
    return _view(db, principal.workspace_id, deployment_id)


def comparable_failures(
    db: Session, principal: Principal, deployment_id: uuid.UUID
) -> list[PastFailure]:
    """Earlier ``ok`` reports of the same application, in the caller's workspace only (Viewer).
    The deployment is looked up in that workspace first, so another workspace's deployment is
    a 404 before any history is read. Empty when there is nothing to compare with."""
    ensure_can(principal, Capability.VIEW)
    row = found(deployment_repository.get_with_context(db, principal.workspace_id, deployment_id))
    return [
        PastFailure(
            deployment_id=report.deployment_id,
            version=version,
            category=AIFailureCategory(report.category or ""),
            severity=AISeverity(report.severity or ""),
            summary=report.summary or "",
            probable_cause=report.probable_cause or "",
        )
        for report, version in report_repository.list_ok_for_application(
            db, principal.workspace_id, row.application_id, exclude_deployment_id=deployment_id
        )
    ]


def request_analysis(db: Session, principal: Principal, deployment_id: uuid.UUID) -> AIAnalysisOut:
    """Queue one ``ai_analysis`` job for a Failed or Unhealthy deployment (Admin, Developer,
    Reviewer). The refusals read the row unlocked, so a request never holds the lock of a
    deployment the state machine may still move; only a Failed or Unhealthy (terminal) row is then
    locked, which serializes concurrent requests, so a request while a job is pending or running
    queues nothing and returns the current view. Refusals write no job and no audit row. Never
    calls the model: the worker does.
    """
    ensure_can(principal, Capability.REQUEST_AI_ANALYSIS)
    workspace_id = principal.workspace_id
    deployment = found(deployment_repository.get(db, workspace_id, deployment_id))
    if not _ai_enabled():
        raise AIDisabledError
    if deployment.status not in ANALYZABLE:
        raise AnalysisNotApplicableError(details={"status": deployment.status})
    # Terminal, so the status can't change between the read above and the lock.
    found(deployment_repository.get_for_update(db, workspace_id, deployment_id))
    prefix = _job_prefix(deployment_id)
    if not job_repository.has_open(db, workspace_id, JobKind.AI_ANALYSIS.value, prefix):
        enqueue(
            db,
            workspace_id,
            JobKind.AI_ANALYSIS,
            DeploymentJobPayload(deployment_id=deployment_id),
            # A done or dead job keeps its key, so each request needs its own.
            dedupe_key=f"{prefix}:retry:{uuid.uuid4().hex}",
        )
        record_audit(
            db,
            principal.actor,
            "deployment.ai_analysis_requested",
            AuditTarget("deployment", deployment_id),
            {},
        )
    db.commit()
    return _view(db, workspace_id, deployment_id)
