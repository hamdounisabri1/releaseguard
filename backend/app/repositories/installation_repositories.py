"""The repositories an installation can access, as the worker last listed them (SCRUM-114).

Always scoped to one workspace. Nothing here commits: the service owns the transaction.
"""

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import InstallationRepository


@dataclass(frozen=True, slots=True)
class RepositoryRecord:
    """One repository to store (what GitHub reported)."""

    github_repository_id: int
    owner: str
    name: str
    default_branch: str
    private: bool
    archived: bool


@dataclass(frozen=True, slots=True)
class SyncCounts:
    added: int = 0
    updated: int = 0
    removed: int = 0

    @property
    def changed(self) -> bool:
        return bool(self.added or self.updated or self.removed)


def list_for_integration(
    db: Session, workspace_id: uuid.UUID, integration_id: uuid.UUID
) -> Sequence[InstallationRepository]:
    return db.scalars(
        select(InstallationRepository)
        .where(
            InstallationRepository.workspace_id == workspace_id,
            InstallationRepository.integration_id == integration_id,
        )
        .order_by(InstallationRepository.owner, InstallationRepository.name)
    ).all()


def replace(
    db: Session,
    workspace_id: uuid.UUID,
    integration_id: uuid.UUID,
    repos: Collection[RepositoryRecord],
    synced_at: datetime,
) -> SyncCounts:
    """Make the stored set equal ``repos``: insert new, update changed, delete missing.
    ``synced_at`` is set on every row kept, so it records the last successful sync.
    """
    stored = {
        row.github_repository_id: row
        for row in list_for_integration(db, workspace_id, integration_id)
    }
    wanted = {repo.github_repository_id: repo for repo in repos}
    added = updated = 0
    for repo_id, repo in wanted.items():
        row = stored.get(repo_id)
        if row is None:
            db.add(
                InstallationRepository(
                    workspace_id=workspace_id,
                    integration_id=integration_id,
                    github_repository_id=repo_id,
                    owner=repo.owner,
                    name=repo.name,
                    default_branch=repo.default_branch,
                    private=repo.private,
                    archived=repo.archived,
                    synced_at=synced_at,
                )
            )
            added += 1
        elif (row.owner, row.name, row.default_branch, row.private, row.archived) != (
            repo.owner,
            repo.name,
            repo.default_branch,
            repo.private,
            repo.archived,
        ):
            row.owner = repo.owner
            row.name = repo.name
            row.default_branch = repo.default_branch
            row.private = repo.private
            row.archived = repo.archived
            updated += 1
        if row is not None:
            row.synced_at = synced_at  # every kept row: the last successful sync
    removed = 0
    for repo_id, row in stored.items():
        if repo_id not in wanted:
            db.delete(row)
            removed += 1
    db.flush()
    return SyncCounts(added, updated, removed)


def delete_for_integration(db: Session, workspace_id: uuid.UUID, integration_id: uuid.UUID) -> int:
    result = db.execute(
        delete(InstallationRepository).where(
            InstallationRepository.workspace_id == workspace_id,
            InstallationRepository.integration_id == integration_id,
        )
    )
    db.flush()
    return int(getattr(result, "rowcount", 0) or 0)
