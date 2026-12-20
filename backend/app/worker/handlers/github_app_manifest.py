"""``github.convert_app_manifest``: trade the manifest code for the new GitHub App's
credentials and store them encrypted (SCRUM-143, ADR-0009).

SCRUM-130 stores the single-use code on a ``converting`` registration and queues this job. The
job reads the registration and refuses early (no GitHub call, so the code stays unspent) when an
App is already configured or there is no ``SECRETS_ENCRYPTION_KEY`` to seal the credentials with.
Otherwise it makes the one unauthenticated GitHub call with no transaction open, then, in a new
transaction, stores the credentials, closes the registration and audits ``github_app.created``
(App id and slug only). The code, the credentials and the key are never logged, audited or put in
an error: only reason codes and class names.

Known limit: the code is single use, so a crash or timeout between GitHub's answer and our commit
ends as ``code_expired`` on the retry. The Admin starts the flow again.

Registered without a configured GitHub App (it is how one gets configured), see
``app/worker/registry.py``.
"""

import asyncio
import functools
import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import get_logger
from app.models.integrations import GitHubAppRegistrationStatus
from app.repositories import github_app_registrations as registrations
from app.schemas.jobs import ConvertAppManifestPayload
from app.services import github_app_manifest_service, instance_settings_service
from app.services.audit import Actor, AuditTarget, record_audit
from app.services.github_client import (
    AppCredentials,
    GitHubPermanentError,
    convert_app_manifest,
)
from app.worker.runner import ClaimedJob, JobContext, JobSpec

logger = get_logger(__name__)

Convert = Callable[[str], Awaitable[AppCredentials]]


def _fail(db: Session, registration_id: uuid.UUID, reason: str) -> bool:
    """Close a still-``converting`` registration as failed; ``False`` if it was already closed."""
    row = registrations.get_for_update(db, registration_id)
    if row is None or row.status != GitHubAppRegistrationStatus.CONVERTING.value:
        return False
    registrations.finish(db, row, GitHubAppRegistrationStatus.FAILED, failure_reason=reason)
    return True


def convert_manifest_spec(settings: Settings, convert: Convert | None = None) -> JobSpec:
    # The code is exchanged where the manifest was sent: GITHUB_API_URL, like every other call.
    do_convert: Convert = convert or functools.partial(
        convert_app_manifest, base_url=settings.github_api_url
    )

    async def handler(context: JobContext) -> None:
        payload = ConvertAppManifestPayload.model_validate(context.job.payload)
        registration_id = payload.registration_id

        def read() -> str | None:
            """The code to convert, or ``None`` when there is nothing (left) to do."""
            with context.session() as db:
                row = registrations.get_for_update(db, registration_id)
                if (
                    row is None
                    or row.status != GitHubAppRegistrationStatus.CONVERTING.value
                    or row.code is None
                ):
                    return None  # a repeat of a finished job
                reason: str | None = None
                if github_app_manifest_service.app_source(db, settings) is not None:
                    reason = "already_configured"
                elif settings.secrets_encryption_keys[0] is None:
                    reason = "encryption_key_missing"
                if reason is not None:
                    registrations.finish(
                        db, row, GitHubAppRegistrationStatus.FAILED, failure_reason=reason
                    )
                    db.commit()
                    logger.warning("github app conversion refused", reason=reason)
                    return None
                code = row.code
                db.commit()
                return code

        code = await asyncio.to_thread(read)
        if code is None:
            return

        def fail(reason: str) -> None:
            with context.session() as db:
                if _fail(db, registration_id, reason):
                    db.commit()
            logger.warning("github app conversion failed", reason=reason)

        # No transaction is open during the call. Never log the code.
        try:
            credentials = await do_convert(code)
        except GitHubPermanentError as exc:
            # 404/422: the code is unknown, already used or older than an hour.
            await asyncio.to_thread(
                fail, "code_expired" if exc.status in (404, 422) else "conversion_failed"
            )
            return
        # A transient error propagates: the runner retries with backoff.

        def write() -> bool:
            """Store the credentials; ``False`` when the registration was closed meanwhile."""
            with context.session() as db:
                row = registrations.get_for_update(db, registration_id)
                if row is None or row.status != GitHubAppRegistrationStatus.CONVERTING.value:
                    return False
                if github_app_manifest_service.app_source(db, settings) is not None:
                    registrations.finish(
                        db,
                        row,
                        GitHubAppRegistrationStatus.FAILED,
                        failure_reason="already_configured",
                    )
                    db.commit()
                    return False
                instance_settings_service.store_github_app(db, settings, credentials)
                registrations.finish(
                    db, row, GitHubAppRegistrationStatus.SUCCEEDED, app_slug=credentials.slug
                )
                record_audit(
                    db,
                    Actor.system(row.workspace_id),
                    "github_app.created",
                    AuditTarget("github_app_registration", row.id),
                    {"app_id": credentials.id, "slug": credentials.slug},
                )
                db.commit()
                return True

        if await asyncio.to_thread(write):
            logger.info("github app credentials stored", app_id=credentials.id)
        else:
            logger.warning("github app credentials dropped", reason="registration_closed")

    def on_dead(db: Session, job: ClaimedJob) -> None:
        # GitHub never answered in time: close the registration so the Admin can start again.
        payload = ConvertAppManifestPayload.model_validate(job.payload)
        _fail(db, payload.registration_id, "conversion_failed")

    return JobSpec(handler, on_dead=on_dead)
