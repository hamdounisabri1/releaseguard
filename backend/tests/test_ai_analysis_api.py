"""`GET`/`POST /deployments/{id}/ai-analysis` (SCRUM-87): who may ask, what a request writes."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.permissions import Role
from app.models import AIFailureReport, AuditLog, Job, Workspace
from app.models.enums import AIReportStatus, DeploymentStatus
from app.repositories import ai_reports
from app.schemas.ai import FailureAnalysis
from app.schemas.jobs import JobKind
from app.services import ai_analysis_service
from tests.conftest import SITE_ORIGIN, sign_in
from tests.factories import (
    Pipeline,
    make_deployment,
    make_pipeline,
    make_workspace,
    make_workspace_user,
)
from tests.snapshots import table_counts
from tests.test_ai_reports import ANALYSIS

ORIGIN = {"Origin": SITE_ORIGIN}
ACTION = "deployment.ai_analysis_requested"


def _url(deployment_id: uuid.UUID) -> str:
    return f"/api/v1/deployments/{deployment_id}/ai-analysis"


def _as(client: AsyncClient, db: Session, workspace_id: uuid.UUID, role: Role) -> uuid.UUID:
    user = make_workspace_user(db, db.get(Workspace, workspace_id), role)  # type: ignore[arg-type]
    sign_in(client, db, user.id, workspace_id)
    return user.id


def _failed(
    db: Session, status: DeploymentStatus = DeploymentStatus.FAILED
) -> tuple[Pipeline, uuid.UUID]:
    pipeline = make_pipeline(db)
    deployment = make_deployment(db, pipeline.release, pipeline.environment, status)
    return pipeline, deployment.id


def _jobs(db: Session, deployment_id: uuid.UUID) -> list[Job]:
    return list(
        db.scalars(
            select(Job).where(
                Job.kind == JobKind.AI_ANALYSIS.value,
                Job.dedupe_key.like(f"ai_analysis:{deployment_id}%"),
            )
        )
    )


def _audits(db: Session, deployment_id: uuid.UUID) -> list[AuditLog]:
    return list(
        db.scalars(
            select(AuditLog).where(AuditLog.action == ACTION, AuditLog.target_id == deployment_id)
        )
    )


@pytest.fixture
def ai_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ai_analysis_service, "_ai_enabled", lambda: True)


@pytest.mark.parametrize("role", [Role.ADMIN, Role.DEVELOPER, Role.REVIEWER])
async def test_a_role_that_may_ask_enqueues_one_analysis_and_audits_it(
    db_client: AsyncClient, db: Session, ai_on: None, role: Role
) -> None:
    pipeline, deployment_id = _failed(db)
    user_id = _as(db_client, db, pipeline.workspace.id, role)

    response = await db_client.post(_url(deployment_id), headers=ORIGIN)

    assert response.status_code == 202, response.text
    assert response.json()["in_progress"] is True
    assert response.json()["enabled"] is True
    assert len(_jobs(db, deployment_id)) == 1
    audit = _audits(db, deployment_id)
    assert [(a.actor_id) for a in audit] == [user_id]


async def test_a_second_request_while_one_is_open_adds_nothing(
    db_client: AsyncClient, db: Session, ai_on: None
) -> None:
    pipeline, deployment_id = _failed(db, DeploymentStatus.UNHEALTHY)
    _as(db_client, db, pipeline.workspace.id, Role.DEVELOPER)
    await db_client.post(_url(deployment_id), headers=ORIGIN)
    before = table_counts(db)

    response = await db_client.post(_url(deployment_id), headers=ORIGIN)

    assert response.status_code == 202
    assert response.json()["in_progress"] is True
    assert table_counts(db) == before
    assert len(_jobs(db, deployment_id)) == 1


async def test_a_request_while_the_job_is_running_adds_nothing(
    db_client: AsyncClient, db: Session, ai_on: None
) -> None:
    pipeline, deployment_id = _failed(db)
    _as(db_client, db, pipeline.workspace.id, Role.REVIEWER)
    await db_client.post(_url(deployment_id), headers=ORIGIN)
    for job in _jobs(db, deployment_id):
        job.status = "running"
    db.flush()
    before = table_counts(db)

    response = await db_client.post(_url(deployment_id), headers=ORIGIN)

    assert response.status_code == 202
    assert response.json()["in_progress"] is True
    assert table_counts(db) == before
    assert len(_jobs(db, deployment_id)) == 1


async def test_a_retry_after_the_job_finished_enqueues_a_new_one(
    db_client: AsyncClient, db: Session, ai_on: None
) -> None:
    pipeline, deployment_id = _failed(db)
    _as(db_client, db, pipeline.workspace.id, Role.DEVELOPER)
    await db_client.post(_url(deployment_id), headers=ORIGIN)
    for job in _jobs(db, deployment_id):
        job.status = "done"
    db.flush()

    response = await db_client.post(_url(deployment_id), headers=ORIGIN)

    assert response.status_code == 202
    assert len(_jobs(db, deployment_id)) == 2
    assert len(_audits(db, deployment_id)) == 2


async def test_a_viewer_can_read_but_not_request(
    db_client: AsyncClient, db: Session, ai_on: None
) -> None:
    pipeline, deployment_id = _failed(db)
    _as(db_client, db, pipeline.workspace.id, Role.VIEWER)
    before = table_counts(db)

    read = await db_client.get(_url(deployment_id))
    write = await db_client.post(_url(deployment_id), headers=ORIGIN)

    assert read.status_code == 200
    assert read.json() == {"enabled": True, "in_progress": False, "report": None}
    assert write.status_code == 403
    assert table_counts(db) == before


async def test_another_workspaces_deployment_is_not_found(
    db_client: AsyncClient, db: Session, ai_on: None
) -> None:
    _, deployment_id = _failed(db)
    _as(db_client, db, make_workspace(db).id, Role.ADMIN)
    before = table_counts(db)

    assert (await db_client.get(_url(deployment_id))).status_code == 404
    assert (await db_client.post(_url(deployment_id), headers=ORIGIN)).status_code == 404
    assert table_counts(db) == before


async def test_a_request_with_ai_disabled_is_refused_and_writes_nothing(
    db_client: AsyncClient, db: Session
) -> None:
    pipeline, deployment_id = _failed(db)
    _as(db_client, db, pipeline.workspace.id, Role.ADMIN)
    before = table_counts(db)

    response = await db_client.post(_url(deployment_id), headers=ORIGIN)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ai_disabled"
    assert table_counts(db) == before
    assert _jobs(db, deployment_id) == []


@pytest.mark.parametrize(
    "status",
    [
        DeploymentStatus.SUCCEEDED,
        DeploymentStatus.QUEUED,
        DeploymentStatus.DEPLOYING,
        DeploymentStatus.VERIFYING,
    ],
)
async def test_a_deployment_that_did_not_fail_cannot_be_analysed(
    db_client: AsyncClient, db: Session, ai_on: None, status: DeploymentStatus
) -> None:
    pipeline, deployment_id = _failed(db, status)
    _as(db_client, db, pipeline.workspace.id, Role.ADMIN)
    before = table_counts(db)

    response = await db_client.post(_url(deployment_id), headers=ORIGIN)

    assert response.status_code == 409
    error = response.json()["error"]
    assert (error["code"], error["details"]) == (
        "analysis_not_applicable",
        {"status": status.value},
    )
    assert table_counts(db) == before


async def test_a_cross_origin_request_is_refused(
    db_client: AsyncClient, db: Session, ai_on: None
) -> None:
    pipeline, deployment_id = _failed(db)
    _as(db_client, db, pipeline.workspace.id, Role.ADMIN)

    response = await db_client.post(_url(deployment_id), headers={"Origin": "https://evil.example"})

    assert response.status_code == 403
    assert _jobs(db, deployment_id) == []


async def test_the_newest_report_is_shown_with_its_hypothesis(
    db_client: AsyncClient, db: Session, ai_on: None
) -> None:
    pipeline, deployment_id = _failed(db)
    _as(db_client, db, pipeline.workspace.id, Role.VIEWER)
    analysis = FailureAnalysis.model_validate(ANALYSIS)
    ai_reports.insert_report(
        db,
        pipeline.workspace.id,
        deployment_id=deployment_id,
        provider="anthropic",
        model_id="m",
        analysis_version=1,
        analysis=analysis,
    )
    db.flush()
    older = datetime.now(UTC) - timedelta(days=1)
    db.add(
        AIFailureReport(
            workspace_id=pipeline.workspace.id,
            deployment_id=deployment_id,
            status=AIReportStatus.UNAVAILABLE.value,
            error_code="timeout",
            model_provider="anthropic",
            model_id="m",
            analysis_version=1,
            created_at=older,
        )
    )
    db.flush()

    body = (await db_client.get(_url(deployment_id))).json()

    assert body["in_progress"] is False
    assert body["report"]["status"] == "ok"
    assert body["report"]["probable_cause"] == analysis.probable_cause
