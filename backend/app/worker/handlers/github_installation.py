"""``github.verify_installation``: confirm with GitHub that the Admin who connected an
installation can access it, then mark the integration active or invalid (SCRUM-113).

The install callback's ``installation_id`` is untrusted (a browser redirect anyone can craft), so
proving it is *an* installation of our App isn't enough. GitHub is reached through an
``InstallationLookup``: ``GitHubAppClient.verify_user_installation`` exchanges the callback's
OAuth code for a user token and looks the id up in that user's ``GET /user/installations``. The
code is cleared whatever the outcome. Without a configured GitHub App and OAuth client this kind
isn't registered (``app/worker/registry.py``), so its jobs wait in ``pending``.
"""

import asyncio
from typing import Protocol

from sqlalchemy.orm import Session

from app.schemas.jobs import VerifyInstallationPayload
from app.services import integration_service
from app.services.integration_service import (
    InstallationInfo,
    PendingVerification,
    VerificationRefused,
)
from app.worker.runner import ClaimedJob, JobContext, JobSpec


class InstallationLookup(Protocol):
    async def verify_user_installation(
        self, code: str, installation_id: int
    ) -> InstallationInfo | VerificationRefused:
        """The installation's account and permissions when the code's user can access it, or
        why not. Raises on transient errors, so the job is retried.
        """
        ...


def verify_installation_spec(lookup: InstallationLookup) -> JobSpec:
    async def handler(context: JobContext) -> None:
        job = context.job
        if job.workspace_id is None:
            raise ValueError("verify_installation job without a workspace")
        workspace_id = job.workspace_id
        payload = VerifyInstallationPayload.model_validate(job.payload)

        def read() -> PendingVerification | None:
            with context.session() as db:
                return integration_service.pending_verification(
                    db, workspace_id, payload.integration_id
                )

        pending = await asyncio.to_thread(read)
        if pending is None:
            return  # disconnected meanwhile, or already verified
        result: InstallationInfo | VerificationRefused
        if pending.oauth_code is None:
            # Linked before the ownership check existed: nothing proves who installed it.
            result = VerificationRefused.NO_USER_AUTHORIZATION
        else:
            # No transaction is open during the calls.
            result = await lookup.verify_user_installation(
                pending.oauth_code, pending.installation_id
            )

        def write() -> None:
            with context.session() as db:
                integration_service.complete_verification(
                    db, workspace_id, payload.integration_id, result
                )
                db.commit()

        await asyncio.to_thread(write)

    def on_dead(db: Session, job: ClaimedJob) -> None:
        # GitHub never answered: don't leave the link pending forever; the Admin can reconnect.
        if job.workspace_id is None:
            return
        payload = VerifyInstallationPayload.model_validate(job.payload)
        integration_service.complete_verification(
            db, job.workspace_id, payload.integration_id, VerificationRefused.GITHUB_UNREACHABLE
        )

    return JobSpec(handler, on_dead)
