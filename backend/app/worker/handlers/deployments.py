"""Deployment jobs: ``deployment.dispatch`` (SCRUM-44), ``deployment.reconcile_run`` (SCRUM-47)
and ``deployment.verify`` (SCRUM-69: one health check per job, see ``verify_spec``).

Dispatch: read what to dispatch in one short transaction → call GitHub with no transaction
open → record the run and move Queued → Deploying in a new transaction (under the row lock).
A retried attempt first looks for a run already named ``deploy-<id>`` (an earlier attempt may
have dispatched it and died before recording it). After an attempt whose outcome is unknown
(``GitHubAmbiguousError``: a 5xx or timeout once the request was sent), later attempts only look
the run up and never dispatch again, so a deployment never starts two runs.
"""

import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.ssrf import Resolver, probe, system_resolver
from app.schemas.jobs import DeploymentJobPayload, VerifyDeploymentPayload
from app.services import deployment_service, health_check_service
from app.services.deployment_service import DispatchImpossibleError, DispatchTarget, RunLookup
from app.services.github_client import (
    DispatchedRun,
    GitHubAmbiguousError,
    GitHubAppClient,
    GitHubPermanentError,
)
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
        # Once an attempt may have started the run, every later failure stays "ambiguous", so
        # a transient error in the lookup (or anywhere else) can't clear the flag and let the
        # next attempt dispatch a second run.
        possibly_dispatched = context.job.last_error == GitHubAmbiguousError.__name__
        try:
            await attempt(context, possibly_dispatched=possibly_dispatched)
        except GitHubAmbiguousError:
            raise
        except Exception as exc:
            if possibly_dispatched:
                raise GitHubAmbiguousError() from exc
            raise

    async def attempt(context: JobContext, *, possibly_dispatched: bool) -> None:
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

        # An earlier attempt may have started the run: from then on only look it up (the runs
        # list can lag a few seconds; each retry waits longer), never dispatch a second run.
        try:
            run = await _existing_run(github, target) if job.attempt > 1 else None
            if run is None and possibly_dispatched:
                raise GitHubAmbiguousError()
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


def reconcile_spec(github: GitHubAppClient, *, dispatch_timeout: timedelta) -> JobSpec:
    """``deployment.reconcile_run`` (SCRUM-47): read a quiet Deploying deployment's run from the
    API and apply it as its webhook would have; ``run_not_found`` once GitHub still doesn't know
    the run ``dispatch_timeout`` after the dispatch. No transaction is open during the call.
    """

    async def handler(context: JobContext) -> None:
        job = context.job
        if job.workspace_id is None:
            raise ValueError("reconcile job without a workspace")
        workspace_id = job.workspace_id
        deployment_id = _payload(job).deployment_id

        def read() -> RunLookup | None:
            with context.session() as db:
                try:
                    return deployment_service.reconcile_lookup(db, workspace_id, deployment_id)
                finally:
                    db.commit()

        lookup = await asyncio.to_thread(read)
        if lookup is None:
            return
        try:
            run = await github.get_run(
                lookup.installation_id,
                owner=lookup.owner,
                repo=lookup.repo,
                run_id=lookup.workflow_run_id,
            )
        except GitHubPermanentError as exc:
            # No access any more (uninstalled, suspended): the deploy timeout sweep ends it.
            logger.warning(
                "reconcile refused by GitHub", deployment_id=str(deployment_id), status=exc.status
            )
            return

        def write() -> str:
            with context.session() as db:
                outcome = deployment_service.reconcile(
                    db,
                    workspace_id,
                    deployment_id,
                    run_found=run is not None,
                    run_status=run.status if run else None,
                    conclusion=run.conclusion if run else None,
                    now=context.now,
                    dispatch_timeout=dispatch_timeout,
                )
                db.commit()
                return outcome

        outcome = await asyncio.to_thread(write)
        logger.info("run reconciled", deployment_id=str(deployment_id), outcome=outcome)

    return JobSpec(handler)


def verify_spec(*, allow_private: bool, resolver: Resolver = system_resolver) -> JobSpec:
    """``deployment.verify`` (SCRUM-69): one health check of a Verifying deployment per job.

    Read what to check in one short transaction → ``ssrf.probe`` with no transaction open → record
    the result and decide in a new one (``health_check_service.record_verification_check``), which
    queues the next check until the deployment is Succeeded or Unhealthy. The first job sets the
    deadline (``verify_timeout_seconds`` after the deployment entered Verifying); the follow-ups
    carry it. It needs no GitHub. When the
    job dies (``on_dead``), the deployment goes Unhealthy (``verification_error``).
    """

    async def handler(context: JobContext) -> None:
        job = context.job
        if job.workspace_id is None:
            raise ValueError("verify job without a workspace")
        workspace_id = job.workspace_id
        payload = VerifyDeploymentPayload.model_validate(job.payload)
        deployment_id = payload.deployment_id

        def read() -> health_check_service.VerifyRequest | None:
            with context.session() as db:
                request = health_check_service.prepare_verification(
                    db,
                    workspace_id,
                    deployment_id,
                    sequence=payload.sequence,
                    deadline=payload.deadline,
                    now=context.now,
                )
                db.commit()
                return request

        request = await asyncio.to_thread(read)
        if request is None:
            return
        result = await probe(
            request.url,
            expected_status=request.expected_status,
            timeout_ms=request.timeout_ms,
            allow_private=allow_private,
            resolver=resolver,
        )

        def write() -> str | None:
            with context.session() as db:
                status = health_check_service.record_verification_check(
                    db,
                    workspace_id,
                    deployment_id,
                    url=request.url,
                    result=result,
                    deadline=request.deadline,
                    sequence=payload.sequence,
                    now=context.now,
                )
                db.commit()
                return status

        status = await asyncio.to_thread(write)
        logger.info(
            "verification check finished",
            deployment_id=str(deployment_id),
            outcome=result.outcome,
            status=status,
        )

    def on_dead(db: Session, job: ClaimedJob) -> None:
        if job.workspace_id is None:
            return
        deployment_service.fail_verification(
            db,
            job.workspace_id,
            VerifyDeploymentPayload.model_validate(job.payload).deployment_id,
            now=datetime.now(UTC),
        )

    return JobSpec(handler, on_dead)
