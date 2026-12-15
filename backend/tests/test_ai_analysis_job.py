"""The ``ai_analysis`` worker job (SCRUM-86): enqueued on Failed / Unhealthy, read-only, and a
failing job never touches the deployment. A stub client stands in for the SDK, a fake for GitHub.
"""

import json
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import AIFailureReport, Deployment, DeploymentEvent, HealthCheck, Job
from app.models.enums import (
    DeploymentErrorCode,
    DeploymentStatus,
    EnvironmentType,
    EventSource,
    HealthCheckKind,
    HealthCheckOutcome,
)
from app.repositories import ai_reports
from app.schemas.ai import FailureAnalysis
from app.schemas.jobs import DeploymentJobPayload, JobKind
from app.services import deployment_service
from app.services.ai.providers import AnthropicProvider
from app.services.ai.sanitizer import sanitize_log
from app.services.ai.service import AIService
from app.services.audit import Actor
from app.services.github_client import (
    FailedJobLog,
    GitHubAppClient,
    GitHubPermanentError,
    GitHubTransientError,
)
from app.worker.handlers.ai import ai_analysis_spec
from app.worker.registry import build_registry
from app.worker.runner import ClaimedJob, JobContext, JobSpec
from tests.factories import Pipeline, make_deployment, make_pipeline
from tests.github_fakes import make_client
from tests.snapshots import table_counts
from tests.test_ai_reports import ANALYSIS
from tests.test_ai_service import StubClient, _reply

NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
RUN_ID = 424242


class FakeGitHub:
    def __init__(self, result: FailedJobLog | None = None, error: Exception | None = None) -> None:
        self.calls: list[tuple[int, int, int]] = []
        self._result = result
        self._error = error

    async def fetch_failed_job_log(
        self, installation_id: int, *, repository_id: int, run_id: int
    ) -> FailedJobLog | None:
        self.calls.append((installation_id, repository_id, run_id))
        if self._error is not None:
            raise self._error
        return self._result


def _log(text: str = "step build\n##[error]Process completed with exit code 1") -> FailedJobLog:
    return FailedJobLog(job_name="deploy", logs=sanitize_log(text))


def _github(fake: FakeGitHub | None) -> GitHubAppClient | None:
    return fake  # type: ignore[return-value]  # only fetch_failed_job_log is used


def _spec(client: StubClient, github: FakeGitHub | None) -> JobSpec:
    provider = AnthropicProvider("key", "claude-test", 30, client=client)
    return ai_analysis_spec(
        AIService(provider),
        _github(github),
        provider="anthropic",
        model_id="claude-test",
        fetch_timeout=5,
    )


def _job(
    workspace_id: uuid.UUID | None,
    deployment_id: uuid.UUID,
    *,
    created_at: datetime | None = None,
) -> ClaimedJob:
    return ClaimedJob(
        id=uuid.uuid4(),
        kind=JobKind.AI_ANALYSIS,
        workspace_id=workspace_id,
        payload=DeploymentJobPayload(deployment_id=deployment_id).model_dump(mode="json"),
        attempt=1,
        max_attempts=3,
        created_at=created_at,
    )


async def _run(
    db: Session, spec: JobSpec, workspace_id: uuid.UUID | None, deployment_id: uuid.UUID
) -> None:
    await spec.handler(
        JobContext(job=_job(workspace_id, deployment_id), session=lambda: nullcontext(db), now=NOW)
    )


def _failed(
    db: Session, *, run: bool = True, status: DeploymentStatus = DeploymentStatus.FAILED
) -> tuple[Pipeline, Deployment]:
    pipeline = make_pipeline(db, environment_type=EnvironmentType.PRODUCTION)
    deployment = make_deployment(db, pipeline.release, pipeline.environment, status)
    if run:
        deployment.workflow_run_id = RUN_ID
    if status is DeploymentStatus.FAILED:
        deployment.error_code = "run_failed"
    db.flush()
    return pipeline, deployment


def _reports(db: Session, deployment: Deployment) -> list[AIFailureReport]:
    return list(
        db.scalars(select(AIFailureReport).where(AIFailureReport.deployment_id == deployment.id))
    )


def _prompt(client: StubClient) -> str:
    (call,) = client.calls
    return str(call["messages"][0]["content"])


GOOD = json.dumps(ANALYSIS)


# --- Enqueue (deployment_service) ---


def _move(db: Session, deployment: Deployment, to: DeploymentStatus) -> None:
    deployment_service.transition(
        db,
        deployment,
        to,
        actor=Actor.system(deployment.workspace_id),
        source=EventSource.WORKER,
        error_code=DeploymentErrorCode.RUN_FAILED if to is DeploymentStatus.FAILED else None,
    )


def _ai_jobs(db: Session, deployment: Deployment) -> list[Job]:
    return list(db.scalars(select(Job).where(Job.kind == JobKind.AI_ANALYSIS.value)))


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (DeploymentStatus.DEPLOYING, DeploymentStatus.FAILED),
        (DeploymentStatus.QUEUED, DeploymentStatus.FAILED),
        (DeploymentStatus.VERIFYING, DeploymentStatus.UNHEALTHY),
    ],
)
def test_failed_and_unhealthy_enqueue_one_analysis_job_when_ai_is_enabled(
    db: Session, monkeypatch: pytest.MonkeyPatch, start: DeploymentStatus, end: DeploymentStatus
) -> None:
    monkeypatch.setattr(deployment_service, "_ai_enabled", lambda: True)
    pipeline = make_pipeline(db)
    deployment = make_deployment(db, pipeline.release, pipeline.environment, start)

    _move(db, deployment, end)

    (job,) = _ai_jobs(db, deployment)
    assert job.dedupe_key == f"ai_analysis:{deployment.id}"
    assert job.workspace_id == deployment.workspace_id
    assert job.payload == {"deployment_id": str(deployment.id)}


def test_no_analysis_job_is_enqueued_when_ai_is_disabled(db: Session) -> None:
    pipeline = make_pipeline(db)
    deployment = make_deployment(
        db, pipeline.release, pipeline.environment, DeploymentStatus.VERIFYING
    )

    _move(db, deployment, DeploymentStatus.UNHEALTHY)

    assert _ai_jobs(db, deployment) == []


def test_a_deployment_that_succeeds_enqueues_no_analysis_job(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deployment_service, "_ai_enabled", lambda: True)
    pipeline = make_pipeline(db)
    deployment = make_deployment(
        db, pipeline.release, pipeline.environment, DeploymentStatus.VERIFYING
    )

    _move(db, deployment, DeploymentStatus.SUCCEEDED)

    assert _ai_jobs(db, deployment) == []


# --- The job ---


async def test_a_failed_run_is_analysed_from_its_log_and_stored(db: Session) -> None:
    pipeline, deployment = _failed(db)
    client = StubClient(_reply(GOOD))
    github = FakeGitHub(_log("docker pull denied\n##[error]Process completed with exit code 1"))
    before = table_counts(db)

    await _run(db, _spec(client, github), pipeline.workspace.id, deployment.id)

    assert github.calls == [
        (pipeline.integration.installation_id, pipeline.application.repository_id, RUN_ID)  # type: ignore[union-attr]
    ]
    (report,) = _reports(db, deployment)
    assert (report.status, report.error_code, report.model_id) == ("ok", None, "claude-test")
    assert report.summary == ANALYSIS["summary"]
    assert "docker pull denied" in _prompt(client)
    assert "run_failed" in _prompt(client)
    # Read-only towards the deployment: same status, no event, no audit row, no job.
    after = table_counts(db)
    assert {k: v for k, v in after.items() if k != "ai_failure_reports"} == {
        k: v for k, v in before.items() if k != "ai_failure_reports"
    }
    assert deployment.status == DeploymentStatus.FAILED.value


async def test_an_unhealthy_deployment_is_analysed_from_its_health_checks(db: Session) -> None:
    pipeline, deployment = _failed(db, status=DeploymentStatus.UNHEALTHY)
    db.add(
        HealthCheck(
            workspace_id=deployment.workspace_id,
            environment_id=deployment.environment_id,
            deployment_id=deployment.id,
            kind=HealthCheckKind.VERIFICATION.value,
            outcome=HealthCheckOutcome.FAIL.value,
            checked_at=NOW,
            http_status=503,
            response_time_ms=87,
            error_message="unexpected_status",
        )
    )
    db.flush()
    client = StubClient(_reply(GOOD))
    github = FakeGitHub(error=AssertionError("GitHub must not be called"))

    await _run(db, _spec(client, github), pipeline.workspace.id, deployment.id)

    assert github.calls == []
    (report,) = _reports(db, deployment)
    assert report.status == "ok"
    prompt = _prompt(client)
    assert "http_status=503" in prompt
    assert "unexpected_status" in prompt
    assert "health_check" in prompt


async def test_a_failure_before_any_run_is_analysed_from_its_events(db: Session) -> None:
    pipeline, deployment = _failed(db, run=False, status=DeploymentStatus.QUEUED)
    deployment.error_code = None
    deployment_service.transition(
        db,
        deployment,
        DeploymentStatus.FAILED,
        actor=Actor.system(deployment.workspace_id),
        source=EventSource.WORKER,
        error_code=DeploymentErrorCode.DISPATCH_FAILED,
        details={"reason": "installation_gone"},
    )
    client = StubClient(_reply(GOOD))

    await _run(db, _spec(client, None), pipeline.workspace.id, deployment.id)

    (report,) = _reports(db, deployment)
    assert report.status == "ok"
    prompt = _prompt(client)
    assert "queued -&gt; failed" in prompt  # the prompt escapes every angle bracket
    assert "installation_gone" in prompt
    assert "dispatch" in prompt


async def test_secrets_in_the_fetched_log_never_reach_the_model(db: Session) -> None:
    pipeline, deployment = _failed(db)
    secret = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    client = StubClient(_reply(GOOD))
    github = FakeGitHub(_log(f"login with {secret}\n##[error]denied"))

    await _run(db, _spec(client, github), pipeline.workspace.id, deployment.id)

    assert secret not in _prompt(client)


async def test_logs_github_no_longer_has_are_unavailable_and_the_model_is_not_called(
    db: Session,
) -> None:
    pipeline, deployment = _failed(db)
    client = StubClient(_reply(GOOD))

    await _run(db, _spec(client, FakeGitHub(None)), pipeline.workspace.id, deployment.id)

    (report,) = _reports(db, deployment)
    assert (report.status, report.error_code) == ("unavailable", "logs_unavailable")
    assert client.calls == []


async def test_a_permanent_github_error_is_unavailable_logs(db: Session) -> None:
    pipeline, deployment = _failed(db)
    client = StubClient(_reply(GOOD))
    github = FakeGitHub(error=GitHubPermanentError(404))

    await _run(db, _spec(client, github), pipeline.workspace.id, deployment.id)

    (report,) = _reports(db, deployment)
    assert report.error_code == "logs_unavailable"
    assert client.calls == []


async def test_a_transient_github_error_is_raised_for_a_retry_and_stores_nothing(
    db: Session,
) -> None:
    pipeline, deployment = _failed(db)
    client = StubClient(_reply(GOOD))
    github = FakeGitHub(error=GitHubTransientError(503))

    with pytest.raises(GitHubTransientError):
        await _run(db, _spec(client, github), pipeline.workspace.id, deployment.id)

    assert _reports(db, deployment) == []
    assert client.calls == []


async def test_a_run_without_an_active_installation_has_unavailable_logs(db: Session) -> None:
    pipeline = make_pipeline(db, integration_status=None)
    deployment = make_deployment(
        db, pipeline.release, pipeline.environment, DeploymentStatus.FAILED
    )
    deployment.workflow_run_id = RUN_ID
    db.flush()
    client = StubClient(_reply(GOOD))
    github = FakeGitHub(_log())

    await _run(db, _spec(client, github), pipeline.workspace.id, deployment.id)

    (report,) = _reports(db, deployment)
    assert report.error_code == "logs_unavailable"
    assert github.calls == []
    assert client.calls == []


async def test_a_worker_without_github_stores_unavailable_logs_for_a_run(db: Session) -> None:
    pipeline, deployment = _failed(db)
    client = StubClient(_reply(GOOD))

    await _run(db, _spec(client, None), pipeline.workspace.id, deployment.id)

    (report,) = _reports(db, deployment)
    assert report.error_code == "logs_unavailable"
    assert client.calls == []


@pytest.mark.parametrize(
    ("client", "code"),
    [
        (StubClient(error=RuntimeError("boom")), "provider_error"),
        (StubClient(_reply("not json")), "invalid_output"),
        (StubClient(_reply(None)), "empty"),
    ],
)
async def test_a_provider_failure_or_invalid_output_is_an_unavailable_report(
    db: Session, client: StubClient, code: str
) -> None:
    pipeline, deployment = _failed(db)

    await _run(db, _spec(client, FakeGitHub(_log())), pipeline.workspace.id, deployment.id)

    (report,) = _reports(db, deployment)
    assert (report.status, report.error_code) == ("unavailable", code)
    assert report.summary is None
    assert deployment.status == DeploymentStatus.FAILED.value


@pytest.mark.parametrize("status", [DeploymentStatus.SUCCEEDED, DeploymentStatus.DEPLOYING])
async def test_a_deployment_that_is_not_failed_is_left_alone(
    db: Session, status: DeploymentStatus
) -> None:
    pipeline, deployment = _failed(db, status=status)
    client = StubClient(_reply(GOOD))
    github = FakeGitHub(_log())

    await _run(db, _spec(client, github), pipeline.workspace.id, deployment.id)

    assert _reports(db, deployment) == []
    assert client.calls == []
    assert github.calls == []


async def test_another_workspaces_deployment_is_not_analysed(db: Session) -> None:
    _pipeline, deployment = _failed(db)
    other = make_pipeline(db)
    client = StubClient(_reply(GOOD))

    await _run(db, _spec(client, FakeGitHub(_log())), other.workspace.id, deployment.id)

    assert _reports(db, deployment) == []
    assert client.calls == []


async def test_a_job_without_a_workspace_is_refused(db: Session) -> None:
    _pipeline, deployment = _failed(db)

    with pytest.raises(ValueError, match="workspace"):
        await _run(db, _spec(StubClient(_reply(GOOD)), None), None, deployment.id)


def test_a_dead_analysis_job_stores_an_unavailable_report_and_nothing_else(db: Session) -> None:
    pipeline, deployment = _failed(db)
    spec = _spec(StubClient(_reply(GOOD)), None)
    events = db.scalars(
        select(DeploymentEvent).where(DeploymentEvent.deployment_id == deployment.id)
    ).all()
    before = table_counts(db)
    assert spec.on_dead is not None

    spec.on_dead(db, _job(pipeline.workspace.id, deployment.id))

    (report,) = _reports(db, deployment)
    assert (report.status, report.error_code) == ("unavailable", "provider_error")
    assert (report.model_provider, report.model_id) == ("anthropic", "claude-test")
    after = table_counts(db)
    assert {k: v for k, v in after.items() if k != "ai_failure_reports"} == {
        k: v for k, v in before.items() if k != "ai_failure_reports"
    }
    assert deployment.status == DeploymentStatus.FAILED.value
    assert len(events) == len(
        db.scalars(
            select(DeploymentEvent).where(DeploymentEvent.deployment_id == deployment.id)
        ).all()
    )


def _stored_ok(db: Session, deployment: Deployment) -> AIFailureReport:
    return ai_reports.insert_report(
        db,
        deployment.workspace_id,
        deployment_id=deployment.id,
        provider="anthropic",
        model_id="claude-test",
        analysis_version=1,
        analysis=FailureAnalysis.model_validate(ANALYSIS),
    )


async def test_a_report_an_earlier_attempt_stored_ends_the_job_and_the_dead_hook(
    db: Session,
) -> None:
    # An attempt cancelled at its lease after its write committed: the retry must not ask the
    # model again, and the dead hook must not hide the `ok` report behind an `unavailable` one.
    pipeline, deployment = _failed(db)
    stored = _stored_ok(db, deployment)
    client, github = StubClient(_reply(GOOD)), FakeGitHub(_log())
    spec = _spec(client, github)
    job = _job(pipeline.workspace.id, deployment.id, created_at=stored.created_at)

    await spec.handler(JobContext(job=job, session=lambda: nullcontext(db), now=NOW))
    assert spec.on_dead is not None
    spec.on_dead(db, job)

    assert (client.calls, github.calls) == ([], [])
    assert _reports(db, deployment) == [stored]


async def test_a_report_older_than_the_job_does_not_stop_a_new_analysis(db: Session) -> None:
    pipeline, deployment = _failed(db)
    stored = _stored_ok(db, deployment)
    client = StubClient(_reply(GOOD))
    spec = _spec(client, FakeGitHub(_log()))
    later = stored.created_at + timedelta(seconds=1)
    job = _job(pipeline.workspace.id, deployment.id, created_at=later)

    await spec.handler(JobContext(job=job, session=lambda: nullcontext(db), now=NOW))

    assert len(client.calls) == 1
    assert len(_reports(db, deployment)) == 2


# --- Registry ---


def _settings(**overrides: Any) -> Settings:
    return Settings(site_origin="http://testserver", database_url="postgresql://x", **overrides)


@pytest.mark.parametrize("with_github", [False, True])
def test_the_analysis_job_is_registered_only_when_ai_is_enabled(with_github: bool) -> None:
    client = make_client() if with_github else None

    assert JobKind.AI_ANALYSIS not in build_registry(_settings(), client)
    assert JobKind.AI_ANALYSIS not in build_registry(_settings(ai_api_key="   "), client)
    assert JobKind.AI_ANALYSIS in build_registry(_settings(ai_api_key="test-key"), client)
