"""The parts of GitHub webhook payloads ReleaseGuard reads. Everything else is ignored."""

from pydantic import BaseModel, ConfigDict, Field


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class _Id(_Lenient):
    id: int


class WorkflowRunPayload(_Lenient):
    id: int
    display_title: str = Field(max_length=1024)
    path: str = Field(max_length=1024)
    status: str | None = None
    conclusion: str | None = None
    html_url: str = ""


class WorkflowRunEvent(_Lenient):
    """``workflow_run`` (actions ``requested``, ``in_progress``, ``completed``)."""

    action: str
    workflow_run: WorkflowRunPayload
    repository: _Id
    installation: _Id | None = None


class WebhookAck(BaseModel):
    """What ReleaseGuard did with a delivery (``applied``, ``duplicate``, ``ignored_event``,
    ``unmatched``, ``mismatch``, ``noted``, ``ignored_state``, ``malformed``).
    """

    outcome: str
