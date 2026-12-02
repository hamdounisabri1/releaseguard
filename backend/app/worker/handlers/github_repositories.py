"""``github.sync_repositories``: store the repositories an active installation can access, for
the "Connect repository" picker (SCRUM-114).

Read the integration (it must be ``active``) → commit → ask GitHub with no transaction open → a new
transaction that locks the integration, checks it is still ``active`` (a disconnect during the call
wins) and replaces the stored list. A GitHub failure changes nothing: the list stays as it was, the
job is retried, and when it ends ``dead`` there is nothing to undo (no ``on_dead`` write).
"""

import asyncio
from collections.abc import Sequence
from typing import Protocol

from app.repositories.installation_repositories import RepositoryRecord
from app.schemas.jobs import SyncRepositoriesPayload
from app.services import integration_service
from app.services.github_client import InstallationRepositoryInfo
from app.worker.runner import JobContext, JobSpec


class RepositoryLister(Protocol):
    async def list_installation_repositories(
        self, installation_id: int
    ) -> Sequence[InstallationRepositoryInfo]:
        """Every repository the installation can access. Raises when GitHub can't answer in
        full, so the job is retried.
        """
        ...


def sync_repositories_spec(lister: RepositoryLister) -> JobSpec:
    async def handler(context: JobContext) -> None:
        job = context.job
        if job.workspace_id is None:
            raise ValueError("sync_repositories job without a workspace")
        workspace_id = job.workspace_id
        payload = SyncRepositoriesPayload.model_validate(job.payload)

        def read() -> int | None:
            with context.session() as db:
                return integration_service.active_installation_id(
                    db, workspace_id, payload.integration_id
                )

        installation_id = await asyncio.to_thread(read)
        if installation_id is None:
            return  # not active (pending, invalid, disconnected): nothing to sync

        # No transaction is open during the call.
        listed = await lister.list_installation_repositories(installation_id)
        records = [
            RepositoryRecord(
                github_repository_id=item.github_repository_id,
                owner=item.owner,
                name=item.name,
                default_branch=item.default_branch,
                private=item.private,
                archived=item.archived,
            )
            for item in listed
        ]

        def write() -> None:
            with context.session() as db:
                integration_service.store_repositories(
                    db, workspace_id, payload.integration_id, records
                )
                db.commit()

        await asyncio.to_thread(write)

    return JobSpec(handler)
