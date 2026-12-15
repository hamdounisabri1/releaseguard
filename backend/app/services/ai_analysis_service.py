"""The ``ai_analysis`` job's data side (SCRUM-86): what to send to the model for a Failed or
Unhealthy deployment, and how to store the outcome.

Read-only towards the deployment: nothing here changes its status, events or audit entries (a
deployment never waits on AI). The only write is one ``ai_failure_reports`` row. Everything that
reaches the model is built here from stored rows or fetched by the worker, and goes through
``sanitize_log`` before it is a ``FailureEvidence``. Never a log, a URL or an exception text.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.models.enums import DeploymentStatus
from app.repositories import ai_reports as report_repository
from app.repositories import applications as application_repository
from app.repositories import deployments as deployment_repository
from app.repositories import health_checks as health_check_repository
from app.repositories import integrations as integration_repository
from app.repositories.ai_reports import ReportErrorCode
from app.schemas.ai import FailureAnalysis
from app.services.ai.prompts import ANALYSIS_VERSION, FailureEvidence
from app.services.ai.sanitizer import SanitizedLog, sanitize_log
from app.services.ai.service import AIResult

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
                check.checked_at.strftime("%H:%M:%SZ"),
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
            f"{event.created_at.strftime('%H:%M:%SZ')} {event.from_status or '-'} -> "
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
