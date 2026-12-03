"""Response body of ``GET /applications/{id}/connection`` (SCRUM-120)."""

import uuid
from enum import StrEnum

from pydantic import BaseModel, Field


class ConnectionItemKey(StrEnum):
    GITHUB_APP = "github_app"
    REPOSITORY_LISTED = "repository_listed"
    REPOSITORY_ID = "repository_id"
    SETUP_PULL_REQUEST = "setup_pull_request"
    FIRST_RELEASE = "first_release"
    FIRST_DEPLOYMENT = "first_deployment"


class ConnectionItemStatus(StrEnum):
    DONE = "done"
    PENDING = "pending"
    FAILED = "failed"


class ConnectionItemOut(BaseModel):
    key: ConnectionItemKey
    status: ConnectionItemStatus = Field(
        description="`done`; `pending` (not yet, or waiting for you or the worker); `failed` "
        "(something went wrong: `fix_hint` says what to do)."
    )
    detail: str = Field(description="One sentence on where this step stands.")
    fix_hint: str | None = Field(
        description="What to do next. `null` when the step is done.",
    )
    guide_url: str | None = Field(
        description="Repository-relative link to the step in `docs/CONNECT_YOUR_REPOSITORY.md`.",
    )


class ConnectionOut(BaseModel):
    application_id: uuid.UUID
    complete: bool = Field(description="Every item is `done`.")
    items: list[ConnectionItemOut] = Field(
        description="In order: App, repository listed, repository id, setup pull request, "
        "first release, first deployment."
    )
