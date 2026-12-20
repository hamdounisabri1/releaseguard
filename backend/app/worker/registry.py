"""The job kinds this worker runs, each with its handler and failure hook.

A kind that isn't registered is never claimed: its jobs wait in ``pending`` until a worker that
knows them runs (handy during a rolling upgrade, and when the GitHub App isn't configured: the
GitHub kinds then wait instead of failing).
"""

from datetime import timedelta

from app.core.config import AI_LEASE_MARGIN_SECONDS, AI_LOG_FETCH_MIN_SECONDS, Settings
from app.core.logging import get_logger
from app.schemas.jobs import JobKind
from app.services.ai.service import build_ai_service
from app.services.github_client import GitHubAppClient
from app.worker.handlers.ai import ai_analysis_spec, ai_release_notes_spec
from app.worker.handlers.deployments import dispatch_spec, reconcile_spec, verify_spec
from app.worker.handlers.github_app_manifest import convert_manifest_spec
from app.worker.handlers.github_installation import verify_installation_spec
from app.worker.handlers.github_repositories import sync_repositories_spec
from app.worker.handlers.github_setup import open_setup_pr_spec, refresh_setup_pr_spec
from app.worker.handlers.health import scheduled_check_spec
from app.worker.runner import JobSpec

logger = get_logger(__name__)


def build_registry(settings: Settings, github: GitHubAppClient | None) -> dict[str, JobSpec]:
    # No GitHub needed: the verification of a Verifying deployment and the scheduled health checks.
    jobs: dict[str, JobSpec] = {
        JobKind.VERIFY_DEPLOYMENT: verify_spec(allow_private=settings.health_check_allow_private),
        JobKind.HEALTH_CHECK: scheduled_check_spec(
            allow_private=settings.health_check_allow_private
        ),
        # The manifest conversion is how a GitHub App gets configured, so it needs none.
        JobKind.CONVERT_GITHUB_APP_MANIFEST: convert_manifest_spec(settings),
    }
    ai = build_ai_service(settings)
    if ai.enabled:
        # The log fetch and the model call share the job's lease (the runner cancels at 90%);
        # Settings guarantees this leaves the fetch at least AI_LOG_FETCH_MIN_SECONDS.
        fetch_timeout = max(
            AI_LOG_FETCH_MIN_SECONDS,
            settings.worker_job_lease_seconds * 0.9
            - settings.ai_timeout_seconds
            - AI_LEASE_MARGIN_SECONDS,
        )
        jobs[JobKind.AI_ANALYSIS] = ai_analysis_spec(
            ai,
            github,
            provider=settings.ai_provider,
            model_id=settings.ai_model,
            fetch_timeout=fetch_timeout,
        )
        jobs[JobKind.AI_RELEASE_NOTES] = ai_release_notes_spec(
            ai, provider=settings.ai_provider, model_id=settings.ai_model
        )
    else:
        logger.info("AI not configured: ai_analysis and ai_release_notes jobs wait in pending")
    if github is None:
        logger.warning(
            "GitHub App not configured: GitHub jobs wait in pending",
            kinds=[
                JobKind.VERIFY_GITHUB_INSTALLATION,
                JobKind.SYNC_GITHUB_REPOSITORIES,
                JobKind.OPEN_SETUP_PR,
                JobKind.REFRESH_SETUP_PR,
                JobKind.DISPATCH_DEPLOYMENT,
                JobKind.RECONCILE_RUN,
            ],
        )
        return jobs
    if github.can_verify_users:
        jobs[JobKind.VERIFY_GITHUB_INSTALLATION] = verify_installation_spec(github)
    else:
        logger.warning(
            "GitHub App OAuth client not configured: installation checks wait in pending",
            kinds=[JobKind.VERIFY_GITHUB_INSTALLATION],
        )
    jobs[JobKind.SYNC_GITHUB_REPOSITORIES] = sync_repositories_spec(github)
    jobs[JobKind.OPEN_SETUP_PR] = open_setup_pr_spec(github, settings)
    jobs[JobKind.REFRESH_SETUP_PR] = refresh_setup_pr_spec(github)
    jobs[JobKind.DISPATCH_DEPLOYMENT] = dispatch_spec(github)
    jobs[JobKind.RECONCILE_RUN] = reconcile_spec(
        github, dispatch_timeout=timedelta(seconds=settings.dispatch_timeout_seconds)
    )
    return jobs
