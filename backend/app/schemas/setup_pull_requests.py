"""Request and response bodies for ``/applications/{id}/setup-pr`` (SCRUM-119)."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import DeployMethod, SetupPullRequestStatus


class SetupPullRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deploy_method: DeployMethod = Field(
        default=DeployMethod.SSH_COMPOSE,
        description="Which `deploy.yml` to add: `ssh_compose` (pull by digest and restart over "
        "SSH) or `custom` (the same guards, with one deploy step for you to replace).",
    )


class SetupPullRequestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    application_id: uuid.UUID
    status: SetupPullRequestStatus = Field(
        description="`requested` while the worker opens it; `opened` once GitHub has the pull "
        "request (`pr_number`, `pr_url`); `needs_permission` when the installation lacks a "
        "permission the setup needs (accept it at `permission_url`, then request again); "
        "`failed` otherwise (`error_code`)."
    )
    deploy_method: DeployMethod
    request_count: int = Field(description="How many times the setup was requested.")
    head_branch: str = Field(description="Always `releaseguard/setup`.")
    base_branch: str | None = Field(description="The repository's default branch it targets.")
    pr_number: int | None
    pr_url: str | None
    permission_url: str | None
    error_code: str | None = Field(
        description="Why it failed: `branch_refused` (the default branch is "
        "`releaseguard/setup`), `github_refused`, `github_error` (GitHub kept failing), "
        "`github_not_connected`, `application_archived`, `repository_id_required`, "
        "`repository_not_in_installation` or `setup_not_renderable`."
    )
    requested_by: uuid.UUID
    created_at: datetime
    updated_at: datetime
