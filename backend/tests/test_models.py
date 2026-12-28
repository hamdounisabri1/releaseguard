"""Schema integration tests against real Postgres: migrations, tenancy FKs, append-only audit."""

import io
import uuid
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.core.logging import configure_logging
from app.core.permissions import Role
from app.models import (
    AIFailureReport,
    ApprovalDecision,
    AuditLog,
    Deployment,
    Environment,
    HealthCheck,
    Workspace,
)
from app.models.deployments import ONE_DECISION_PER_REVIEWER
from app.models.enums import ActorType, ApprovalDecisionType, DeploymentStatus, EnvironmentType
from tests.conftest import alembic_config, build_app, client_for
from tests.factories import (
    make_application,
    make_deployment,
    make_environment,
    make_release,
    make_user,
    make_workspace,
    make_workspace_user,
)

TABLES = {
    "users",
    "workspaces",
    "workspace_members",
    "sessions",
    "applications",
    "environments",
    "audit_logs",
    "login_attempts",
    "releases",
    "deployments",
    "deployment_events",
    "integrations",
    "webhook_deliveries",
    "jobs",
    "installation_repositories",
    "setup_pull_requests",
    "approval_decisions",
    "health_checks",
    "ai_failure_reports",
    "ai_release_notes",
    "member_invites",
}


def test_migrations_downgrade_upgrade_and_match_the_models(engine: Engine) -> None:
    config = alembic_config()

    command.downgrade(config, "base")
    assert set(inspect(engine).get_table_names()) <= {"alembic_version"}

    command.upgrade(config, "head")
    assert set(inspect(engine).get_table_names()) >= TABLES

    command.check(config)  # raises if the models and the migrations have drifted


def test_downgrading_past_0010_drops_test_health_checks_and_upgrades_again(
    engine: Engine,
) -> None:
    config = alembic_config()
    with Session(engine) as session:
        environment = make_environment(session, make_application(session, make_workspace(session)))
        for kind in ("test", "scheduled"):
            session.add(
                HealthCheck(
                    workspace_id=environment.workspace_id,
                    environment_id=environment.id,
                    kind=kind,
                    outcome="pass",
                )
            )
        session.commit()

    try:
        command.downgrade(config, "0009")
        with engine.connect() as connection:
            kinds = connection.execute(text("SELECT kind FROM health_checks")).scalars().all()
        assert kinds == ["scheduled"]

        command.upgrade(config, "head")
        command.check(config)
    finally:
        # The rows above were committed: rebuild the schema so no other test sees them.
        command.downgrade(config, "base")
        command.upgrade(config, "head")


def test_environment_cannot_reference_an_application_in_another_workspace(db: Session) -> None:
    own, other = make_workspace(db), make_workspace(db)
    application = make_application(db, own)

    db.add(
        Environment(
            workspace_id=other.id,
            application_id=application.id,
            environment_type=EnvironmentType.DEVELOPMENT.value,
        )
    )
    with pytest.raises(IntegrityError, match="fk_environments_application_id_applications"):
        db.flush()


def test_application_has_one_environment_per_type(db: Session) -> None:
    application = make_application(db, make_workspace(db))
    make_environment(db, application, EnvironmentType.PRODUCTION)

    with pytest.raises(IntegrityError, match="uq_environments_application_id_environment_type"):
        make_environment(db, application, EnvironmentType.PRODUCTION)


def test_emails_must_be_stored_lowercase(db: Session) -> None:
    with pytest.raises(IntegrityError, match="ck_users_email_lowercase"):
        make_user(db, email="Admin@Example.com")


def _audit_row(db: Session) -> AuditLog:
    workspace = make_workspace(db)
    row = AuditLog(
        workspace_id=workspace.id,
        actor_type=ActorType.SYSTEM.value,
        action="test.action",
        target_type="workspace",
        target_id=workspace.id,
    )
    db.add(row)
    db.flush()
    return row


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_logs SET action = 'tampered' WHERE id = :id",
        "DELETE FROM audit_logs WHERE id = :id",
    ],
)
def test_audit_logs_refuse_update_and_delete(db: Session, statement: str) -> None:
    row = _audit_row(db)

    with pytest.raises(DBAPIError, match="audit_logs is append-only"):
        db.execute(text(statement), {"id": row.id})


def test_audit_logs_refuse_truncate(db: Session) -> None:
    _audit_row(db)

    with pytest.raises(DBAPIError, match="audit_logs is append-only"):
        db.execute(text("TRUNCATE audit_logs"))


def _decision(db: Session, deployment: Deployment, reviewer_id: uuid.UUID) -> ApprovalDecision:
    row = ApprovalDecision(
        workspace_id=deployment.workspace_id,
        deployment_id=deployment.id,
        reviewer_id=reviewer_id,
        decision=ApprovalDecisionType.APPROVE.value,
    )
    db.add(row)
    db.flush()
    return row


def _awaiting_deployment(db: Session) -> tuple[Workspace, Deployment]:
    workspace = make_workspace(db)
    application = make_application(db, workspace)
    environment = make_environment(db, application, EnvironmentType.PRODUCTION)
    deployment = make_deployment(
        db, make_release(db, application), environment, DeploymentStatus.AWAITING_APPROVAL
    )
    return workspace, deployment


def test_a_reviewer_decides_once_per_deployment(db: Session) -> None:
    workspace, deployment = _awaiting_deployment(db)
    reviewer = make_workspace_user(db, workspace, Role.REVIEWER)
    _decision(db, deployment, reviewer.id)

    with pytest.raises(IntegrityError, match=ONE_DECISION_PER_REVIEWER):
        _decision(db, deployment, reviewer.id)


def test_approval_decision_must_be_approve_or_reject(db: Session) -> None:
    workspace, deployment = _awaiting_deployment(db)
    reviewer = make_workspace_user(db, workspace, Role.REVIEWER)
    db.add(
        ApprovalDecision(
            workspace_id=workspace.id,
            deployment_id=deployment.id,
            reviewer_id=reviewer.id,
            decision="maybe",
        )
    )

    with pytest.raises(IntegrityError, match="ck_approval_decisions_decision"):
        db.flush()


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE approval_decisions SET decision = 'reject' WHERE id = :id",
        "DELETE FROM approval_decisions WHERE id = :id",
    ],
)
def test_approval_decisions_refuse_update_and_delete(db: Session, statement: str) -> None:
    workspace, deployment = _awaiting_deployment(db)
    row = _decision(db, deployment, make_workspace_user(db, workspace, Role.REVIEWER).id)

    with pytest.raises(DBAPIError, match="approval_decisions is append-only"):
        db.execute(text(statement), {"id": row.id})


def test_approval_decisions_refuse_truncate(db: Session) -> None:
    workspace, deployment = _awaiting_deployment(db)
    _decision(db, deployment, make_workspace_user(db, workspace, Role.REVIEWER).id)

    with pytest.raises(DBAPIError, match="approval_decisions is append-only"):
        db.execute(text("TRUNCATE approval_decisions"))


def test_approval_decision_cannot_point_at_a_deployment_in_another_workspace(db: Session) -> None:
    workspace, deployment = _awaiting_deployment(db)
    other = make_workspace(db)
    db.add(
        ApprovalDecision(
            workspace_id=other.id,
            deployment_id=deployment.id,
            reviewer_id=make_workspace_user(db, workspace, Role.REVIEWER).id,
            decision=ApprovalDecisionType.APPROVE.value,
        )
    )

    with pytest.raises(IntegrityError, match="fk_approval_decisions_deployment_id_deployments"):
        db.flush()


def _report(deployment: Deployment, **overrides: Any) -> AIFailureReport:
    fields: dict[str, Any] = {
        "workspace_id": deployment.workspace_id,
        "deployment_id": deployment.id,
        "status": "ok",
        "model_provider": "anthropic",
        "model_id": "claude-test",
        "analysis_version": 1,
        "summary": "The build failed.",
        "category": "build",
        "severity": "high",
        "probable_cause": "A missing dependency.",
        "evidence_json": ["npm ERR! 404"],
        "recommendations_json": ["Pin the dependency."],
    }
    fields.update(overrides)
    return AIFailureReport(**fields)


def _unavailable(deployment: Deployment, **overrides: Any) -> AIFailureReport:
    fields: dict[str, Any] = {
        "status": "unavailable",
        "error_code": "invalid_output",
        "summary": None,
        "category": None,
        "severity": None,
        "probable_cause": None,
        "evidence_json": None,
        "recommendations_json": None,
    }
    fields.update(overrides)
    return _report(deployment, **fields)


def test_an_ok_report_with_every_field_inserts(db: Session) -> None:
    _, deployment = _awaiting_deployment(db)
    report = _report(deployment)
    db.add(report)
    db.flush()

    assert report.created_at is not None
    assert report.evidence_json == ["npm ERR! 404"]


def test_an_unavailable_report_with_an_error_code_inserts(db: Session) -> None:
    _, deployment = _awaiting_deployment(db)
    db.add(_unavailable(deployment))
    db.flush()


@pytest.mark.parametrize(
    "overrides",
    [
        {"summary": None},
        {"evidence_json": None},
        {"error_code": "invalid_output"},
    ],
)
def test_an_ok_report_needs_the_whole_analysis_and_no_error_code(
    db: Session, overrides: dict[str, Any]
) -> None:
    _, deployment = _awaiting_deployment(db)
    db.add(_report(deployment, **overrides))

    with pytest.raises(IntegrityError, match="ck_ai_failure_reports_result_matches_status"):
        db.flush()


@pytest.mark.parametrize(
    "overrides",
    [{"summary": "Something."}, {"category": "build"}, {"error_code": None}],
)
def test_an_unavailable_report_has_no_analysis_and_needs_an_error_code(
    db: Session, overrides: dict[str, Any]
) -> None:
    _, deployment = _awaiting_deployment(db)
    db.add(_unavailable(deployment, **overrides))

    with pytest.raises(IntegrityError, match="ck_ai_failure_reports_result_matches_status"):
        db.flush()


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"category": "sorcery"}, "ck_ai_failure_reports_category"),
        ({"severity": "extreme"}, "ck_ai_failure_reports_severity"),
        # An unknown status also fails the shape check; Postgres names the first one it meets.
        ({"status": "maybe"}, "ck_ai_failure_reports_(status|result_matches_status)"),
        ({"analysis_version": 0}, "ck_ai_failure_reports_analysis_version"),
    ],
)
def test_an_ai_report_refuses_values_outside_the_enums(
    db: Session, overrides: dict[str, Any], constraint: str
) -> None:
    _, deployment = _awaiting_deployment(db)
    db.add(_report(deployment, **overrides))

    with pytest.raises(IntegrityError, match=constraint):
        db.flush()


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE ai_failure_reports SET severity = 'low' WHERE id = :id",
        "DELETE FROM ai_failure_reports WHERE id = :id",
    ],
)
def test_ai_reports_refuse_update_and_delete(db: Session, statement: str) -> None:
    _, deployment = _awaiting_deployment(db)
    report = _report(deployment)
    db.add(report)
    db.flush()

    with pytest.raises(DBAPIError, match="ai_failure_reports is append-only"):
        db.execute(text(statement), {"id": report.id})


def test_ai_reports_refuse_truncate(db: Session) -> None:
    _, deployment = _awaiting_deployment(db)
    db.add(_report(deployment))
    db.flush()

    with pytest.raises(DBAPIError, match="ai_failure_reports is append-only"):
        db.execute(text("TRUNCATE ai_failure_reports"))


def test_ai_report_cannot_point_at_a_deployment_in_another_workspace(db: Session) -> None:
    _, deployment = _awaiting_deployment(db)
    other = make_workspace(db)
    db.add(_report(deployment, workspace_id=other.id))

    with pytest.raises(IntegrityError, match="fk_ai_failure_reports_deployment_id_deployments"):
        db.flush()


def test_user_actor_must_name_the_user(db: Session) -> None:
    workspace = make_workspace(db)
    db.add(
        AuditLog(
            workspace_id=workspace.id,
            actor_type=ActorType.USER.value,
            action="test.action",
            target_type="workspace",
        )
    )
    with pytest.raises(IntegrityError, match="ck_audit_logs_actor_id"):
        db.flush()


def test_sqlalchemy_hides_bound_parameters(engine: Engine) -> None:
    with engine.connect() as connection, pytest.raises(DBAPIError) as caught:
        connection.execute(text("SELECT CAST(:value AS integer)"), {"value": "token-abc-123"})

    assert "SQL parameters hidden" in str(caught.value)


async def test_a_database_error_500_never_logs_row_values() -> None:
    """Postgres echoes values in its own messages; the 500 handler must not log them."""
    app = build_app()
    stream = io.StringIO()
    configure_logging("INFO", stream=stream)

    async with client_for(app) as client:
        response = await client.get("/api/v1/_test/db-error")

    assert response.status_code == 500
    output = stream.getvalue()
    assert "token-abc-123" not in output
    assert "unhandled database error" in output
    assert "InvalidTextRepresentation" in output
