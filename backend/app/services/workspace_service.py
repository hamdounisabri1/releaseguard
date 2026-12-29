"""The workspace: read it, and let an Admin change its settings."""

import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.core.permissions import Capability
from app.models import Workspace
from app.repositories import identity as identity_repository
from app.repositories import members as member_repository
from app.schemas.workspace import WorkspaceDetailOut, WorkspaceSettings, WorkspaceSettingsUpdate
from app.services.audit import AuditTarget, record_audit
from app.services.auth_service import Principal
from app.services.authz import ensure_can, ensure_still_can, found


def settings_for(db: Session, workspace_id: uuid.UUID) -> WorkspaceSettings:
    """The workspace's settings, with defaults for any key the stored row doesn't have."""
    workspace = found(identity_repository.get_workspace(db, workspace_id))
    return WorkspaceSettings.model_validate(workspace.settings or {})


def _detail(workspace: Workspace) -> WorkspaceDetailOut:
    return WorkspaceDetailOut(
        id=workspace.id,
        name=workspace.name,
        slug=workspace.slug,
        settings=WorkspaceSettings.model_validate(workspace.settings or {}),
    )


def get_workspace(db: Session, principal: Principal) -> WorkspaceDetailOut:
    ensure_can(principal, Capability.VIEW)
    return _detail(found(identity_repository.get_workspace(db, principal.workspace_id)))


def update_settings(
    db: Session, principal: Principal, body: WorkspaceSettingsUpdate
) -> WorkspaceDetailOut:
    """403 ``forbidden`` when the caller lost the right while the request ran."""
    ensure_can(principal, Capability.MANAGE_WORKSPACE)
    # The workspace row before the membership, as a membership change takes them (the other
    # order deadlocks with a removal). It also makes two Admins' changes follow each other.
    member_repository.lock_workspace(db, principal.workspace_id)
    ensure_still_can(db, principal, Capability.MANAGE_WORKSPACE)
    workspace = found(identity_repository.get_workspace(db, principal.workspace_id))
    db.refresh(workspace)  # re-read under the lock, or the merge undoes another change
    current = WorkspaceSettings.model_validate(workspace.settings or {})
    merged = WorkspaceSettings.model_validate(
        {**current.model_dump(), **body.model_dump(exclude_unset=True)}
    )
    old, new = current.model_dump(mode="json"), merged.model_dump(mode="json")
    changes: dict[str, dict[str, Any]] = {
        key: {"from": old[key], "to": new[key]} for key in new if old[key] != new[key]
    }
    if changes:
        # Keep any key this version doesn't know (a newer one may have written it).
        workspace.settings = {**(workspace.settings or {}), **new}
        record_audit(
            db,
            principal.actor,
            "workspace.settings_updated",
            AuditTarget("workspace", workspace.id),
            {"changes": changes},
        )
        db.commit()
    return _detail(workspace)
