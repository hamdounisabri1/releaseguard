"""``POST /github/webhooks``: signed GitHub App deliveries (SCRUM-45).

No session and no CSRF check (``app/core/security.py`` exempts exactly this method and path):
the credential is the ``X-Hub-Signature-256`` HMAC, verified over the raw body **before** it is
parsed. An unset ``GITHUB_WEBHOOK_SECRET`` refuses every delivery.
"""

from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.deps import DbSession
from app.core.errors import AppError, UnauthorizedError, UnprocessableError
from app.core.logging import get_logger
from app.core.webhooks import signature_matches
from app.schemas.errors import ErrorResponse
from app.schemas.github import WebhookAck
from app.services import github_webhook_service

logger = get_logger(__name__)

router = APIRouter(prefix="/github", tags=["github"])

# GitHub caps payloads at 25 MB; workflow_run deliveries are a few tens of KB.
MAX_BODY_BYTES = 1024 * 1024


class InvalidSignatureError(UnauthorizedError):
    code = "invalid_signature"
    message = "Missing or invalid webhook signature."


class PayloadTooLargeError(AppError):
    status_code = 413
    code = "payload_too_large"
    message = "The delivery is too large."


@dataclass(frozen=True, slots=True)
class SignedDelivery:
    delivery_id: str
    event: str
    body: bytes


async def _read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise PayloadTooLargeError()
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise PayloadTooLargeError()
    return bytes(body)


async def signed_delivery(request: Request) -> SignedDelivery:
    """The delivery, once its signature checks out; 401 otherwise (nothing parsed or stored)."""
    secret = request.app.state.settings.github_webhook_secret
    body = await _read_body(request)
    key = secret.get_secret_value().encode() if secret is not None else b""
    if not signature_matches(key, body, request.headers.get("x-hub-signature-256")):
        logger.warning("webhook refused", reason="signature" if key else "secret_unset")
        raise InvalidSignatureError()
    delivery_id = request.headers.get("x-github-delivery", "")
    event = request.headers.get("x-github-event", "")
    if not (0 < len(delivery_id) <= 64) or not (0 < len(event) <= 50):
        raise UnprocessableError("Missing GitHub delivery headers.", code="invalid_delivery")
    return SignedDelivery(delivery_id, event, body)


@router.post(
    "/webhooks",
    responses={
        401: {"model": ErrorResponse, "description": "Missing or invalid signature."},
        413: {"model": ErrorResponse, "description": "Body over 1 MB."},
        422: {"model": ErrorResponse, "description": "Missing delivery headers."},
    },
    summary="GitHub App webhook (HMAC-signed; `workflow_run` moves deployments)",
)
def github_webhook(
    delivery: Annotated[SignedDelivery, Depends(signed_delivery)], db: DbSession
) -> WebhookAck:
    outcome = github_webhook_service.handle_delivery(
        db, delivery.delivery_id, delivery.event, delivery.body
    )
    return WebhookAck(outcome=outcome)
