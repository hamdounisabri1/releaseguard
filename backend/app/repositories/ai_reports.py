"""AI failure reports, always scoped to one workspace. Append-only: a trigger refuses UPDATE
and DELETE, so this module only inserts and reads.
"""

import uuid
from typing import Literal, get_args

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app.models import AIFailureReport, Deployment, Release
from app.models.enums import AIReportStatus
from app.schemas.ai import FailureAnalysis
from app.services.ai.providers import AIErrorCode

INVALID_OUTPUT = "invalid_output"
# GitHub had no job log to give (no failed job, or the log is missing or expired): SCRUM-80.
LOGS_UNAVAILABLE = "logs_unavailable"
ReportErrorCode = AIErrorCode | Literal["invalid_output", "logs_unavailable"]
REPORT_ERROR_CODES = frozenset((*get_args(AIErrorCode), INVALID_OUTPUT, LOGS_UNAVAILABLE))


def insert_report(
    db: Session,
    workspace_id: uuid.UUID,
    *,
    deployment_id: uuid.UUID,
    provider: str,
    model_id: str,
    analysis_version: int,
    analysis: FailureAnalysis | None,
    error_code: ReportErrorCode | None = None,
) -> AIFailureReport:
    """Store a validated analysis as is, or, with ``analysis=None``, an ``unavailable`` row.

    The unavailable row keeps every result column NULL (the CHECK requires it) and a reason code
    (``error_code``, default ``invalid_output``). A deployment of another workspace fails the
    composite foreign key. An unknown ``error_code``, or one given with an analysis, raises
    ``ValueError`` before anything is written.
    """
    if error_code is not None and (analysis is not None or error_code not in REPORT_ERROR_CODES):
        raise ValueError("error_code must be a known reason code, and only without an analysis")
    if analysis is None:
        report = AIFailureReport(
            workspace_id=workspace_id,
            deployment_id=deployment_id,
            status=AIReportStatus.UNAVAILABLE.value,
            error_code=error_code or INVALID_OUTPUT,
            model_provider=provider,
            model_id=model_id,
            analysis_version=analysis_version,
            summary=None,
            category=None,
            severity=None,
            probable_cause=None,
            evidence_json=None,
            recommendations_json=None,
        )
    else:
        report = AIFailureReport(
            workspace_id=workspace_id,
            deployment_id=deployment_id,
            status=AIReportStatus.OK.value,
            error_code=None,
            model_provider=provider,
            model_id=model_id,
            analysis_version=analysis_version,
            summary=analysis.summary,
            category=analysis.category.value,
            severity=analysis.severity.value,
            probable_cause=analysis.probable_cause,
            evidence_json=list(analysis.evidence),
            recommendations_json=list(analysis.recommendations),
        )
    db.add(report)
    db.flush()
    return report


def list_ok_for_application(
    db: Session,
    workspace_id: uuid.UUID,
    application_id: uuid.UUID,
    *,
    exclude_deployment_id: uuid.UUID,
    limit: int = 10,
) -> list[tuple[AIFailureReport, str]]:
    """Newest ``ok`` report of each other deployment of the application, with its release
    version, newest first. Every join is on the workspace, so another workspace's rows (even
    for an application of the same name) never show up."""
    newest = (
        select(AIFailureReport.id)
        .join(
            Deployment,
            (Deployment.id == AIFailureReport.deployment_id)
            & (Deployment.workspace_id == AIFailureReport.workspace_id),
        )
        .join(
            Release,
            (Release.id == Deployment.release_id)
            & (Release.workspace_id == Deployment.workspace_id),
        )
        .where(
            AIFailureReport.workspace_id == workspace_id,
            AIFailureReport.status == AIReportStatus.OK.value,
            AIFailureReport.deployment_id != exclude_deployment_id,
            Release.application_id == application_id,
        )
        .order_by(AIFailureReport.deployment_id, AIFailureReport.created_at.desc())
        .ext(distinct_on(AIFailureReport.deployment_id))
        .subquery()
    )
    rows = db.execute(
        select(AIFailureReport, Release.version)
        .join(
            Deployment,
            (Deployment.id == AIFailureReport.deployment_id)
            & (Deployment.workspace_id == AIFailureReport.workspace_id),
        )
        .join(
            Release,
            (Release.id == Deployment.release_id)
            & (Release.workspace_id == Deployment.workspace_id),
        )
        .where(AIFailureReport.workspace_id == workspace_id, AIFailureReport.id.in_(select(newest)))
        .order_by(AIFailureReport.created_at.desc())
        .limit(limit)
    ).all()
    return [(report, version) for report, version in rows]


def latest_for_deployment(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID
) -> AIFailureReport | None:
    """The deployment's newest report (``ok`` or ``unavailable``), or ``None`` when it has none."""
    return db.scalar(
        select(AIFailureReport)
        .where(
            AIFailureReport.workspace_id == workspace_id,
            AIFailureReport.deployment_id == deployment_id,
        )
        .order_by(AIFailureReport.created_at.desc())
        .limit(1)
    )
