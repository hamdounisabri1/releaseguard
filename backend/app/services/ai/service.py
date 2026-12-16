"""``AIService``: the one door to a language model (worker only, read-only).

Disabled (no ``AI_API_KEY``): ``complete`` returns ``None`` and nothing else changes. A provider
failure never raises: it becomes an outcome carrying a reason code.
"""

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings
from app.core.logging import get_logger
from app.schemas.ai import (
    FAILURE_ANALYSIS_JSON_SCHEMA,
    FAILURE_COMPARISON_JSON_SCHEMA,
    LOG_SUMMARY_JSON_SCHEMA,
    NO_COMPARABLE_FAILURES,
    RELEASE_NOTES_JSON_SCHEMA,
    FailureAnalysis,
    FailureComparison,
    LogSummary,
    PastFailure,
    ReleaseNotes,
    parse_failure_analysis,
    parse_failure_comparison,
    parse_log_summary,
    parse_release_notes,
)
from app.services.ai.prompts import (
    COMPARE_VERSION,
    FailureEvidence,
    Prompt,
    ReleaseNotesEvidence,
    build_compare_prompt,
    build_failure_prompt,
    build_release_notes_prompt,
    build_summary_prompt,
)
from app.services.ai.providers import (
    AIProvider,
    AIProviderError,
    AIRequest,
    AnthropicProvider,
)
from app.services.ai.sanitizer import SanitizedLog

logger = get_logger(__name__)


@dataclass(frozen=True)
class AIResult[T]:
    """``value`` is set only for a valid answer; else ``error_code`` says why (the provider's
    code, or ``invalid_output``). ``version`` is the prompt version."""

    value: T | None
    error_code: str | None
    provider: str
    model_id: str
    version: int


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

    async def _structured[T](
        self,
        prompt: Prompt,
        json_schema: dict[str, Any],
        parser: Callable[[str | None], T | None],
    ) -> AIResult[T] | None:
        outcome = await self.complete(
            AIRequest(system=prompt.system, user=prompt.user, json_schema=json_schema)
        )
        if outcome is None:
            return None
        version = prompt.analysis_version
        if outcome.text is None:
            return AIResult(None, outcome.error_code, outcome.provider, outcome.model_id, version)
        value = parser(outcome.text)
        code = None if value is not None else "invalid_output"
        return AIResult(value, code, outcome.provider, outcome.model_id, version)

    async def analyze_deployment_failure(
        self, evidence: FailureEvidence
    ) -> AIResult[FailureAnalysis] | None:
        return await self._structured(
            build_failure_prompt(evidence), FAILURE_ANALYSIS_JSON_SCHEMA, parse_failure_analysis
        )

    async def summarize_pipeline_logs(
        self, logs: SanitizedLog, *, application: str, version: str
    ) -> AIResult[LogSummary] | None:
        prompt = build_summary_prompt(logs, application=application, version=version)
        return await self._structured(prompt, LOG_SUMMARY_JSON_SCHEMA, parse_log_summary)

    async def generate_release_notes(
        self, evidence: ReleaseNotesEvidence
    ) -> AIResult[ReleaseNotes] | None:
        return await self._structured(
            build_release_notes_prompt(evidence), RELEASE_NOTES_JSON_SCHEMA, parse_release_notes
        )

    async def compare_deployment_failures(
        self, current: FailureAnalysis, history: Sequence[PastFailure]
    ) -> AIResult[FailureComparison] | None:
        """Compare a failure with earlier ``ok`` reports of the same application (``history``,
        loaded by the caller after its authorization check). No history means no model call.
        Ids the model returns that are not in ``history`` are dropped."""
        provider = self._provider
        if provider is None:
            return None
        if not history:
            empty = FailureComparison(
                summary=NO_COMPARABLE_FAILURES, similar=[], recurring_pattern=None
            )
            return AIResult(empty, None, provider.name, provider.model_id, COMPARE_VERSION)
        result = await self._structured(
            build_compare_prompt(current, history),
            FAILURE_COMPARISON_JSON_SCHEMA,
            parse_failure_comparison,
        )
        if result is None or result.value is None:
            return result
        known = {item.deployment_id for item in history}
        seen: set[uuid.UUID] = set()
        similar = []
        for item in result.value.similar:
            if item.deployment_id in known and item.deployment_id not in seen:
                seen.add(item.deployment_id)
                similar.append(item)
        value = result.value.model_copy(update={"similar": similar})
        return AIResult(value, None, result.provider, result.model_id, result.version)


def build_ai_service(settings: Settings) -> AIService:
    key = settings.ai_api_key
    if key is None or not settings.ai_enabled:
        return AIService(None)
    provider = AnthropicProvider(
        api_key=key.get_secret_value(),
        model=settings.ai_model,
        timeout=settings.ai_timeout_seconds,
    )
    return AIService(provider)
