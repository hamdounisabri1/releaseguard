"""``ai_analysis`` (SCRUM-86): explain a Failed or Unhealthy deployment.

Read what to analyse in one short transaction → fetch the failed job's log from GitHub (Failed
with a run) with no transaction open → ask the model with no transaction open → store one
``ai_failure_reports`` row in a new transaction. The job never changes the deployment: a failing
job ends ``dead`` and ``on_dead`` only stores an ``unavailable`` report (``ai.md``). A report
already written since the job was enqueued (an attempt cancelled at its lease after its write
committed) ends the job: no second model call, and no ``unavailable`` row on top of it.
"""

import asyncio

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.repositories.ai_reports import ReportErrorCode
from app.schemas.jobs import DeploymentJobPayload, ReleaseJobPayload
from app.services import ai_analysis_service, release_notes_service
from app.services.ai.prompts import ReleaseNotesEvidence
from app.services.ai.service import AIService
from app.services.github_client import GitHubAppClient, GitHubPermanentError
from app.worker.runner import ClaimedJob, JobContext, JobSpec

logger = get_logger(__name__)

LOGS_UNAVAILABLE: ReportErrorCode = "logs_unavailable"


def ai_analysis_spec(
    ai: AIService,
    github: GitHubAppClient | None,
    *,
    provider: str,
    model_id: str,
    fetch_timeout: float,
) -> JobSpec:
    """``provider`` and ``model_id`` label the reports that have no model answer. A transient
    GitHub error or a fetch past ``fetch_timeout`` is raised, so the job retries; a log GitHub
    can't give (or a missing client or installation) is an ``unavailable`` report with
    ``logs_unavailable`` and no model call."""

    async def handler(context: JobContext) -> None:
        job = context.job
        if job.workspace_id is None:
            raise ValueError("ai analysis job without a workspace")
        workspace_id = job.workspace_id
        deployment_id = DeploymentJobPayload.model_validate(job.payload).deployment_id

        def read() -> ai_analysis_service.AnalysisRequest | None:
            with context.session() as db:
                if ai_analysis_service.reported_since(
                    db, workspace_id, deployment_id, job.created_at
                ):
                    return None
                request = ai_analysis_service.prepare_analysis(db, workspace_id, deployment_id)
                db.commit()
                return request

        def store_unavailable(code: ReportErrorCode) -> None:
            with context.session() as db:
                ai_analysis_service.record_unavailable(
                    db,
                    workspace_id,
                    deployment_id,
                    provider=provider,
                    model_id=model_id,
                    code=code,
                )
                db.commit()

        request = await asyncio.to_thread(read)
        if request is None:
            logger.info("ai analysis skipped", deployment_id=str(deployment_id))
            return
        logs = request.logs
        unavailable = request.unavailable
        source = request.log_source
        if unavailable is None and source is not None:
            if github is None:
                unavailable = LOGS_UNAVAILABLE
            else:
                try:
                    async with asyncio.timeout(fetch_timeout):
                        fetched = await github.fetch_failed_job_log(
                            source.installation_id,
                            repository_id=source.repository_id,
                            run_id=source.run_id,
                        )
                except GitHubPermanentError:
                    fetched = None  # a retry can't fix it
                if fetched is None:
                    unavailable = LOGS_UNAVAILABLE
                else:
                    logs = fetched.logs
        if unavailable is not None or logs is None:
            await asyncio.to_thread(store_unavailable, unavailable or LOGS_UNAVAILABLE)
            logger.info(
                "ai analysis unavailable",
                deployment_id=str(deployment_id),
                reason=unavailable or LOGS_UNAVAILABLE,
            )
            return

        result = await ai.analyze_deployment_failure(request.evidence(logs))
        if result is None:  # AI disabled since the job was queued
            return

        def write() -> None:
            with context.session() as db:
                ai_analysis_service.record_result(db, workspace_id, deployment_id, result)
                db.commit()

        await asyncio.to_thread(write)
        logger.info(
            "ai analysis stored",
            deployment_id=str(deployment_id),
            ok=result.value is not None,
            reason=result.error_code,
        )

    def on_dead(db: Session, job: ClaimedJob) -> None:
        if job.workspace_id is None:
            return
        deployment_id = DeploymentJobPayload.model_validate(job.payload).deployment_id
        if ai_analysis_service.reported_since(db, job.workspace_id, deployment_id, job.created_at):
            return
        ai_analysis_service.record_unavailable(
            db,
            job.workspace_id,
            deployment_id,
            provider=provider,
            model_id=model_id,
            code="provider_error",
        )

    return JobSpec(handler, on_dead)


def ai_release_notes_spec(ai: AIService, *, provider: str, model_id: str) -> JobSpec:
    """``ai_release_notes`` (SCRUM-141): draft notes for one release from stored rows only.

    Same shape as the analysis job: read → commit → ask the model with no transaction open → one
    ``ai_release_notes`` row in a new transaction. ``provider`` and ``model_id`` label the row
    ``on_dead`` stores when the model never answered. A row written since the job was enqueued
    ends it."""

    async def handler(context: JobContext) -> None:
        job = context.job
        if job.workspace_id is None:
            raise ValueError("ai release notes job without a workspace")
        workspace_id = job.workspace_id
        release_id = ReleaseJobPayload.model_validate(job.payload).release_id

        def read() -> ReleaseNotesEvidence | None:
            with context.session() as db:
                if release_notes_service.notes_since(db, workspace_id, release_id, job.created_at):
                    return None
                evidence = release_notes_service.prepare_notes(db, workspace_id, release_id)
                db.commit()
                return evidence

        evidence = await asyncio.to_thread(read)
        if evidence is None:
            logger.info("ai release notes skipped", release_id=str(release_id))
            return

        result = await ai.generate_release_notes(evidence)
        if result is None:  # AI disabled since the job was queued
            return

        def write() -> None:
            with context.session() as db:
                release_notes_service.record_result(db, workspace_id, release_id, result)
                db.commit()

        await asyncio.to_thread(write)
        logger.info(
            "ai release notes stored",
            release_id=str(release_id),
            ok=result.value is not None,
            reason=result.error_code,
        )

    def on_dead(db: Session, job: ClaimedJob) -> None:
        if job.workspace_id is None:
            return
        release_id = ReleaseJobPayload.model_validate(job.payload).release_id
        if release_notes_service.notes_since(db, job.workspace_id, release_id, job.created_at):
            return
        release_notes_service.record_unavailable(
            db,
            job.workspace_id,
            release_id,
            provider=provider,
            model_id=model_id,
            code="provider_error",
        )

    return JobSpec(handler, on_dead)
