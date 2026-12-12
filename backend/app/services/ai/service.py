"""``AIService``: the one door to a language model (worker only, read-only).

Disabled (no ``AI_API_KEY``): ``complete`` returns ``None`` and nothing else changes. A provider
failure never raises: it becomes an outcome carrying a reason code.
"""

from dataclasses import dataclass

from app.core.config import Settings
from app.core.logging import get_logger
from app.services.ai.providers import (
    AIProvider,
    AIProviderError,
    AIRequest,
    AnthropicProvider,
)

logger = get_logger(__name__)


@dataclass(frozen=True)
class AIOutcome:
    text: str | None
    error_code: str | None
    provider: str
    model_id: str


class AIService:
    def __init__(self, provider: AIProvider | None) -> None:
        self._provider = provider

    @property
    def enabled(self) -> bool:
        return self._provider is not None

    async def complete(self, request: AIRequest) -> AIOutcome | None:
        provider = self._provider
        if provider is None:
            return None
        try:
            text = await provider.complete(request)
        except AIProviderError as exc:
            logger.warning(
                "AI call failed", reason=exc.code, provider=provider.name, model=provider.model_id
            )
            return AIOutcome(None, exc.code, provider.name, provider.model_id)
        except Exception as exc:
            logger.warning(
                "AI call failed",
                reason="provider_error",
                error=type(exc).__name__,
                provider=provider.name,
                model=provider.model_id,
            )
            return AIOutcome(None, "provider_error", provider.name, provider.model_id)
        return AIOutcome(text, None, provider.name, provider.model_id)


def build_ai_service(settings: Settings) -> AIService:
    key = settings.ai_api_key
    if key is None:
        return AIService(None)
    provider = AnthropicProvider(
        api_key=key.get_secret_value(),
        model=settings.ai_model,
        timeout=settings.ai_timeout_seconds,
    )
    return AIService(provider)
