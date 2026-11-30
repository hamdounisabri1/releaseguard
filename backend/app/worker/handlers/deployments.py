"""Deployment jobs: ``deployment.dispatch`` (SCRUM-44).

Dispatch: read what to dispatch in one short transaction → call GitHub with no transaction
open → record the run and move Queued → Deploying in a new transaction (under the row lock).
A retried attempt first looks for a run already named ``deploy-<id>`` (an earlier attempt may
have dispatched it and died before recording it), so a deployment never starts two runs.
"""

import asyncio
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.schemas.jobs import DeploymentJobPayload
from app.services import deployment_service
from app.services.deployment_service import DispatchImpossibleError, DispatchTarget
from app.services.github_client import DispatchedRun, GitHubAppClient, GitHubPermanentError
from app.worker.runner import ClaimedJob, JobContext, JobSpec

logger = get_logger(__name__)


def _payload(job: ClaimedJob) -> DeploymentJobPayload:
    return DeploymentJobPayload.model_validate(job.payload)


async def _existing_run(github: GitHubAppClient, target: DispatchTarget) -> DispatchedRun | None:
    run = await github.find_run_by_title(
        target.installation_id,
        owner=target.owner,
        repo=target.repo,
        workflow_file=target.workflow_file,
        workflow_path=target.workflow_path,
        ref=target.ref,
        title=deployment_service.run_name(target.deployment_id),
        created_after=target.created_at - deployment_service.RUN_SEARCH_SKEW,
    )
    return DispatchedRun(run.id, run.html_url) if run else None


def dispatch_spec(github: GitHubAppClient) -> JobSpec:
    async def handler(context: JobContext) -> None:
        job = context.job
        if job.workspace_id is None:
            raise ValueError("dispatch job without a workspace")
        workspace_id = job.workspace_id
        deployment_id = _payload(job).deployment_id

        def fail(reason: str) -> None:
            with context.session() as db:
                deployment_service.fail_dispatch(
                    db, workspace_id, deployment_id, reason=reason, now=context.now
                )
                db.commit()

        def read() -> DispatchTarget | None:
            with context.session() as db:
                try:
                    return deployment_service.prepare_dispatch(db, workspace_id, deployment_id)
                finally:
                    db.commit()

        try:
            target = await asyncio.to_thread(read)
        except DispatchImpossibleError as exc:
            await asyncio.to_thread(fail, exc.reason)
            return
        if target is None:
            return  # dispatched by an earlier attempt, or no longer queued

        try:
            run = await _existing_run(github, target) if job.attempt > 1 else None
            if run is None:
                run = await github.dispatch_workflow(
                    target.installation_id,
                    owner=target.owner,
                    repo=target.repo,
                    workflow_file=target.workflow_file,
                    ref=target.ref,
                    inputs=target.inputs,
                )
        except GitHubPermanentError as exc:
            await asyncio.to_thread(fail, f"github_{exc.status}")
            return

        def write(run: DispatchedRun, now: datetime) -> None:
            with context.session() as db:
                deployment_service.record_dispatch(
                    db,
                    workspace_id,
                    deployment_id,
                    workflow_run_id=run.workflow_run_id,
                    workflow_url=run.html_url,
                    now=now,
                )
                db.commit()

        await asyncio.to_thread(write, run, context.now)
        logger.info(
            "deployment dispatched",
            deployment_id=str(deployment_id),
            workflow_run_id=run.workflow_run_id,
        )

    def on_dead(db: Session, job: ClaimedJob) -> None:
        # GitHub kept failing: the deployment must not stay Queued forever (guide §8.2).
        if job.workspace_id is None:
            return
        deployment_service.fail_dispatch(
            db, job.workspace_id, _payload(job).deployment_id, reason="retries_exhausted"
        )

    return JobSpec(handler, on_dead)
