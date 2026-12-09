"""The job kinds this worker runs, each with its handler and failure hook.

A kind that isn't registered is never claimed: its jobs wait in ``pending`` until a worker that
knows them runs (handy during a rolling upgrade, and when the GitHub App isn't configured: the
GitHub kinds then wait instead of failing).
"""

from datetime import timedelta

from app.core.config import Settings
from app.core.logging import get_logger
from app.schemas.jobs import JobKind
from app.services.github_client import GitHubAppClient
from app.worker.handlers.deployments import dispatch_spec, reconcile_spec, verify_spec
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
    }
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
