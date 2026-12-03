"""``github.open_setup_pr`` (SCRUM-119, ADR-0008): open, or update, the application's setup pull
request from ``releaseguard/setup`` into its default branch.

Read and re-check what to send (one short transaction, committed) → call GitHub with no
transaction open → record the outcome in a new transaction, only if the row still serves this
job's ``request_count``:

- opened: ``opened`` with the pull request's number and URL;
- the installation lacks a permission (``GitHubNeedsPermissionError``): ``needs_permission``
  with the link where an Admin accepts it; no pull request;
- the default branch is ``releaseguard/setup`` (``SetupBranchRefusedError``): ``failed``,
  ``branch_refused``; nothing was written to the repository;
- the installation can't reach the repository, or it moved to another owner
  (``GitHubRepositoryNotInInstallationError``): ``failed``, ``repository_not_in_installation``;
- any other refusal: ``failed``, ``github_refused``;
- a transient error is raised, so the runner retries it with backoff; once it is ``dead``,
  ``on_dead`` records ``failed``, ``github_error``.

``github.refresh_setup_pr`` (SCRUM-120) reads the pull request's state (open, closed or merged)
with a read-only token and stores it, so the connection checklist knows when it was merged
without a webhook. A refusal (403/404) leaves the stored state unchanged and is logged.
"""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import get_logger
from app.models.enums import PullRequestState
from app.schemas.jobs import OpenSetupPullRequestPayload, RefreshSetupPullRequestPayload
from app.services import setup_pr_service
from app.services.github_client import (
    GitHubNeedsPermissionError,
    GitHubPermanentError,
    GitHubRepositoryNotInInstallationError,
    OpenedPullRequest,
    SetupBranchRefusedError,
    SetupFile,
)
from app.services.setup_pr_service import SetupImpossibleError, SetupTarget
from app.worker.runner import ClaimedJob, JobContext, JobSpec

logger = get_logger(__name__)


class SetupPullRequestOpener(Protocol):
    async def open_setup_pull_request(
        self,
        installation_id: int,
        *,
        repository_id: int,
        owner: str,
        files: Sequence[SetupFile],
        commit_message: str,
        title: str,
        body: str,
    ) -> OpenedPullRequest: ...


class PullRequestStateReader(Protocol):
    async def get_pull_request_state(
        self,
        installation_id: int,
        *,
        repository_id: int,
        number: int,
    ) -> PullRequestState: ...


def _payload(job: ClaimedJob) -> OpenSetupPullRequestPayload:
    return OpenSetupPullRequestPayload.model_validate(job.payload)


def permission_url(settings: Settings, installation_id: int) -> str:
    """Where an Admin reviews and accepts the App's requested permissions."""
    return f"{settings.github_web_url.rstrip('/')}/settings/installations/{int(installation_id)}"


def open_setup_pr_spec(github: SetupPullRequestOpener, settings: Settings) -> JobSpec:
    async def handler(context: JobContext) -> None:
        job = context.job
        if job.workspace_id is None:
            raise ValueError("open_setup_pr job without a workspace")
        workspace_id = job.workspace_id
        payload = _payload(job)
        setup_id, count = payload.setup_pull_request_id, payload.request_count

        def fail(code: str) -> None:
            with context.session() as db:
                setup_pr_service.record_failed(db, workspace_id, setup_id, count, code=code)
                db.commit()

        def read() -> SetupTarget | None:
            with context.session() as db:
                try:
                    return setup_pr_service.prepare_open(
                        db, workspace_id, setup_id, count, settings
                    )
                finally:
                    db.commit()

        try:
            target = await asyncio.to_thread(read)
        except SetupImpossibleError as exc:
            await asyncio.to_thread(fail, exc.code)
            return
        if target is None:
            return  # a newer request took over, or this one is finished

        # No transaction is open during the calls.
        try:
            opened = await github.open_setup_pull_request(
                target.installation_id,
                repository_id=target.repository_id,
                owner=target.owner,
                files=[SetupFile(path, content) for path, content in target.files.items()],
                commit_message=setup_pr_service.COMMIT_MESSAGE,
                title=target.title,
                body=target.body,
            )
        except GitHubNeedsPermissionError:
            url = permission_url(settings, target.installation_id)

            def needs_permission() -> None:
                with context.session() as db:
                    setup_pr_service.record_needs_permission(
                        db, workspace_id, setup_id, count, url=url
                    )
                    db.commit()

            await asyncio.to_thread(needs_permission)
            return
        except SetupBranchRefusedError:
            await asyncio.to_thread(fail, "branch_refused")
            return
        except GitHubRepositoryNotInInstallationError:
            await asyncio.to_thread(fail, "repository_not_in_installation")
            return
        except GitHubPermanentError as exc:
            logger.warning("setup pull request refused by GitHub", status=exc.status)
            await asyncio.to_thread(fail, "github_refused")
            return

        def write() -> bool:
            with context.session() as db:
                recorded = setup_pr_service.record_opened(
                    db,
                    workspace_id,
                    setup_id,
                    count,
                    installation_id=target.installation_id,
                    number=opened.number,
                    url=opened.url,
                    base_branch=opened.base,
                )
                db.commit()
                return recorded

        if await asyncio.to_thread(write):
            logger.info("setup pull request opened", pr_number=opened.number)

    def on_dead(db: Session, job: ClaimedJob) -> None:
        # GitHub kept failing: show it as failed rather than ``requested`` for good.
        if job.workspace_id is None:
            return
        payload = _payload(job)
        setup_pr_service.record_failed(
            db,
            job.workspace_id,
            payload.setup_pull_request_id,
            payload.request_count,
            code="github_error",
        )

    return JobSpec(handler, on_dead)


def refresh_setup_pr_spec(github: PullRequestStateReader) -> JobSpec:
    async def handler(context: JobContext) -> None:
        job = context.job
        if job.workspace_id is None:
            raise ValueError("refresh_setup_pr job without a workspace")
        workspace_id = job.workspace_id
        payload = RefreshSetupPullRequestPayload.model_validate(job.payload)
        setup_id = payload.setup_pull_request_id

        def read() -> setup_pr_service.RefreshTarget | None:
            with context.session() as db:
                try:
                    return setup_pr_service.prepare_refresh(
                        db, workspace_id, setup_id, payload.pr_number
                    )
                finally:
                    db.commit()

        def stamp() -> None:
            # Unreadable now: move the row behind the others in the sweep's order.
            with context.session() as db:
                setup_pr_service.mark_checked(
                    db, workspace_id, setup_id, payload.pr_number, datetime.now(UTC)
                )
                db.commit()

        target = await asyncio.to_thread(read)
        if target is None:
            # merged meanwhile, replaced, disconnected or archived: nothing to refresh
            await asyncio.to_thread(stamp)
            return

        # No transaction is open during the call.
        try:
            state = await github.get_pull_request_state(
                target.installation_id,
                repository_id=target.repository_id,
                number=target.pr_number,
            )
        except GitHubPermanentError as exc:
            # 403/404 (no access, deleted, renamed): the stored state stays as it was.
            logger.warning("setup pull request state not readable", status=exc.status)
            await asyncio.to_thread(stamp)
            return

        def write() -> bool:
            with context.session() as db:
                recorded = setup_pr_service.record_pr_state(
                    db,
                    workspace_id,
                    setup_id,
                    pr_number=target.pr_number,
                    installation_id=target.installation_id,
                    state=state,
                    now=datetime.now(UTC),
                )
                db.commit()
                return recorded

        if await asyncio.to_thread(write):
            logger.info("setup pull request state refreshed", pr_state=state.value)

    return JobSpec(handler)
