"""Storing AI failure reports: a valid analysis as is, anything else as "unavailable"."""

import json
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import AIFailureReport, Deployment, Workspace
from app.models.enums import DeploymentStatus, EnvironmentType
from app.repositories.ai_reports import insert_report
from app.schemas.ai import parse_failure_analysis
from tests.factories import (
    make_application,
    make_deployment,
    make_environment,
    make_release,
    make_workspace,
)

ANALYSIS = {
    "summary": "The deploy job could not pull the image.",
    "category": "permissions",
    "severity": "critical",
    "probable_cause": "The registry token lacks the read:packages scope.",
    "evidence": ["denied: permission_denied: read_package", "exit code 1"],
    "recommendations": ["Grant read:packages to the token."],
}


def _failed_deployment(db: Session) -> tuple[Workspace, Deployment]:
    workspace = make_workspace(db)
    application = make_application(db, workspace)
    environment = make_environment(db, application, EnvironmentType.PRODUCTION)
    deployment = make_deployment(
        db, make_release(db, application), environment, DeploymentStatus.FAILED
    )
    return workspace, deployment


def _store(db: Session, workspace: Workspace, deployment: Deployment, text: str) -> AIFailureReport:
    return insert_report(
        db,
        workspace.id,
        deployment_id=deployment.id,
        provider="anthropic",
        model_id="claude-test",
        analysis_version=1,
        analysis=parse_failure_analysis(text),
    )


def test_a_valid_analysis_is_stored_as_is(db: Session) -> None:
    workspace, deployment = _failed_deployment(db)

    report = _store(db, workspace, deployment, json.dumps(ANALYSIS))
    db.expire(report)

    assert report.status == "ok"
    assert report.error_code is None
    assert report.summary == ANALYSIS["summary"]
    assert report.category == "permissions"
    assert report.severity == "critical"
    assert report.probable_cause == ANALYSIS["probable_cause"]
    assert report.evidence_json == ANALYSIS["evidence"]
    assert report.recommendations_json == ANALYSIS["recommendations"]
    assert (report.model_provider, report.model_id, report.analysis_version) == (
        "anthropic",
        "claude-test",
        1,
    )
    assert report.deployment_id == deployment.id
    assert report.workspace_id == workspace.id


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "summary: failed\ncategory: build",
        json.dumps({k: v for k, v in ANALYSIS.items() if k != "summary"}),
        json.dumps({**ANALYSIS, "extra": 1}),
        json.dumps({**ANALYSIS, "category": "sorcery"}),
        json.dumps({**ANALYSIS, "recommendations": []}),
    ],
    ids=["text", "yaml", "missing-field", "extra-field", "bad-enum", "no-recommendations"],
)
def test_invalid_output_is_stored_as_unavailable(db: Session, text: str) -> None:
    workspace, deployment = _failed_deployment(db)

    report = _store(db, workspace, deployment, text)
    db.expire(report)

    assert report.status == "unavailable"
    assert report.error_code == "invalid_output"
    assert report.summary is None
    assert report.category is None
    assert report.severity is None
    assert report.probable_cause is None
    assert report.evidence_json is None
    assert report.recommendations_json is None


def test_a_provider_error_code_is_kept(db: Session) -> None:
    workspace, deployment = _failed_deployment(db)

    report = insert_report(
        db,
        workspace.id,
        deployment_id=deployment.id,
        provider="anthropic",
        model_id="claude-test",
        analysis_version=1,
        analysis=None,
        error_code="timeout",
    )

    assert report.status == "unavailable"
    assert report.error_code == "timeout"


def test_logs_unavailable_is_stored_as_unavailable(db: Session) -> None:
    workspace, deployment = _failed_deployment(db)

    report = insert_report(
        db,
        workspace.id,
        deployment_id=deployment.id,
        provider="anthropic",
        model_id="claude-test",
        analysis_version=1,
        analysis=None,
        error_code="logs_unavailable",
    )
    db.expire(report)

    assert report.status == "unavailable"
    assert report.error_code == "logs_unavailable"
    assert report.summary is None


@pytest.mark.parametrize(
    ("analysis", "error_code"),
    [
        (None, "provider_error_rate_limited_upstream"),  # not a known code
        (None, "Timeout"),
        (ANALYSIS, "timeout"),  # a code with an analysis would be dropped silently
    ],
)
def test_an_unknown_or_misplaced_error_code_is_refused(
    db: Session, analysis: dict[str, Any] | None, error_code: str
) -> None:
    workspace, deployment = _failed_deployment(db)
    parsed = None if analysis is None else parse_failure_analysis(json.dumps(analysis))

    with pytest.raises(ValueError, match="error_code"):
        insert_report(
            db,
            workspace.id,
            deployment_id=deployment.id,
            provider="anthropic",
            model_id="claude-test",
            analysis_version=1,
            analysis=parsed,
            error_code=error_code,  # type: ignore[arg-type]
        )

    assert db.scalars(select(AIFailureReport)).all() == []


def test_a_report_for_another_workspaces_deployment_is_refused(db: Session) -> None:
    _, deployment = _failed_deployment(db)
    other = make_workspace(db)
    kwargs: dict[str, Any] = {
        "deployment_id": deployment.id,
        "provider": "anthropic",
        "model_id": "claude-test",
        "analysis_version": 1,
        "analysis": parse_failure_analysis(json.dumps(ANALYSIS)),
    }

    with pytest.raises(IntegrityError, match="fk_ai_failure_reports_deployment_id_deployments"):
        insert_report(db, other.id, **kwargs)


def test_reports_accumulate_per_deployment(db: Session) -> None:
    workspace, deployment = _failed_deployment(db)

    _store(db, workspace, deployment, "not json")
    _store(db, workspace, deployment, json.dumps(ANALYSIS))

    rows = db.scalars(
        select(AIFailureReport).where(AIFailureReport.deployment_id == deployment.id)
    ).all()
    assert sorted(r.status for r in rows) == ["ok", "unavailable"]
