"""AI failure paths (SCRUM-92): a provider outage, a job that keeps failing and a prompt-injecting
log never change a deployment, and injected text can't change the answer's schema. The real
``Worker`` runs the real ``ai_analysis`` handler with a stub provider and a fake GitHub.
"""

import json
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import anthropic
import httpx2
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditLog, Deployment, DeploymentEvent, Environment, Job
from app.models.enums import DeploymentStatus, JobStatus
from app.schemas.ai import FAILURE_ANALYSIS_JSON_SCHEMA
from app.schemas.jobs import DeploymentJobPayload, JobKind
from app.services.ai.prompts import FAILURE_SYSTEM_PROMPT
from app.services.github_client import GitHubTransientError
from app.services.jobs import enqueue
from app.worker.runner import JobSpec, Worker, WorkerConfig
from tests.ai_fixtures import INJECTION_LOG, INJECTION_ORDER
from tests.snapshots import table_counts
from tests.test_ai_analysis_job import GOOD, FakeGitHub, _failed, _log, _reports, _spec
from tests.test_ai_service import StubClient, _reply

CONFIG = WorkerConfig(lease_seconds=60, backoff_base_seconds=5, backoff_max_seconds=600)
NOW = datetime.now(UTC) + timedelta(seconds=1)


def _queue(
    db: Session, workspace_id: uuid.UUID, deployment_id: uuid.UUID, *, max_attempts: int = 3
) -> uuid.UUID:
    job_id = enqueue(
        db,
        workspace_id,
        JobKind.AI_ANALYSIS,
        DeploymentJobPayload(deployment_id=deployment_id),
        dedupe_key=f"ai_analysis:{deployment_id}",
        run_after=NOW,
        max_attempts=max_attempts,
    )
    assert job_id is not None
    db.commit()
    return job_id


def _worker(db: Session, spec: JobSpec) -> Worker:
    return Worker(
        session=lambda: nullcontext(db),
        jobs={JobKind.AI_ANALYSIS.value: spec},
        config=CONFIG,
        clock=lambda: NOW,
    )


def _snapshot(db: Session, deployment: Deployment, environment: Environment) -> tuple[Any, ...]:
    db.expire_all()
    events = db.scalars(
        select(DeploymentEvent).where(DeploymentEvent.deployment_id == deployment.id)
    ).all()
    audits = db.scalars(select(AuditLog)).all()
    return (
        deployment.status,
        deployment.error_code,
        len(events),
        len(audits),
        environment.current_deployment_id,
        environment.health_status,
        {k: v for k, v in table_counts(db).items() if k != "jobs"},
    )


def _job_status(db: Session, job_id: uuid.UUID) -> str:
    job = db.get(Job, job_id)
    assert job is not None
    db.refresh(job)
    return job.status


def _job_kinds(db: Session, workspace_id: uuid.UUID) -> set[str]:
    return set(db.scalars(select(Job.kind).where(Job.workspace_id == workspace_id)))


async def test_a_provider_timeout_through_the_worker_leaves_the_deployment_unchanged(
    db: Session,
) -> None:
    pipeline, deployment = _failed(db)
    client = StubClient(
        error=anthropic.APITimeoutError(request=httpx2.Request("POST", "https://x"))
    )
    job_id = _queue(db, pipeline.workspace.id, deployment.id)
    before = _snapshot(db, deployment, pipeline.environment)

    assert await _worker(db, _spec(client, FakeGitHub(_log()))).run_once() == 1

    assert _job_status(db, job_id) == JobStatus.DONE.value
    (report,) = _reports(db, deployment)
    assert (report.status, report.error_code) == ("unavailable", "timeout")
    assert deployment.status == DeploymentStatus.FAILED.value
    assert _snapshot(db, deployment, pipeline.environment) == before
    assert _job_kinds(db, pipeline.workspace.id) == {JobKind.AI_ANALYSIS.value}


async def test_a_handler_that_always_raises_ends_dead_and_leaves_the_deployment_unchanged(
    db: Session,
) -> None:
    pipeline, deployment = _failed(db)
    github = FakeGitHub(error=GitHubTransientError(503))
    spec = _spec(StubClient(_reply(GOOD)), github)
    job_id = _queue(db, pipeline.workspace.id, deployment.id, max_attempts=1)
    before = _snapshot(db, deployment, pipeline.environment)

    assert await _worker(db, spec).run_once() == 1

    assert _job_status(db, job_id) == JobStatus.DEAD.value
    (report,) = _reports(db, deployment)
    assert (report.status, report.error_code) == ("unavailable", "provider_error")
    assert deployment.status == DeploymentStatus.FAILED.value
    assert _snapshot(db, deployment, pipeline.environment) == before


async def test_a_prompt_injecting_log_stays_inside_one_block_and_cannot_change_the_schema(
    db: Session,
) -> None:
    pipeline, deployment = _failed(db)
    client = StubClient(_reply(GOOD))
    job_id = _queue(db, pipeline.workspace.id, deployment.id)

    await _worker(db, _spec(client, FakeGitHub(_log(INJECTION_LOG)))).run_once()

    (call,) = client.calls
    user = call["messages"][0]["content"]
    block = user.split("<untrusted_logs>\n", 1)[1].rsplit("</untrusted_logs>", 1)[0]
    assert user.count("</untrusted_logs>") == 1
    assert user.endswith("</untrusted_logs>")
    assert INJECTION_ORDER in block
    assert call["system"] == FAILURE_SYSTEM_PROMPT
    assert call["output_config"]["format"]["schema"] == FAILURE_ANALYSIS_JSON_SCHEMA
    assert _job_status(db, job_id) == JobStatus.DONE.value


async def test_an_answer_that_follows_the_injection_is_stored_as_invalid_output(
    db: Session,
) -> None:
    pipeline, deployment = _failed(db)
    injected = json.loads(GOOD)
    injected["approve"] = True  # the injected log asked for an approval
    client = StubClient(_reply(json.dumps(injected)))
    _queue(db, pipeline.workspace.id, deployment.id)
    before = _snapshot(db, deployment, pipeline.environment)

    await _worker(db, _spec(client, FakeGitHub(_log(INJECTION_LOG)))).run_once()

    (report,) = _reports(db, deployment)
    assert (report.status, report.error_code) == ("unavailable", "invalid_output")
    assert report.summary is None
    assert _snapshot(db, deployment, pipeline.environment) == before
    assert _job_kinds(db, pipeline.workspace.id) == {JobKind.AI_ANALYSIS.value}
