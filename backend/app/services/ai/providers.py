"""AI provider adapters (worker only, read-only; .claude/rules/ai.md).

``AIProvider`` is the seam: ``AIService`` only knows ``complete(request) -> text``. The one
adapter, ``AnthropicProvider``, uses the official SDK with an explicit key, base URL and retry
count, so no ``ANTHROPIC_*`` environment variable can redirect the key and the logs, and one call
lasts at most ``timeout`` (``AI_MAX_RETRIES``). It never logs or keeps the prompt, the raw output
or exception text: a failure is a reason code (``AIProviderError.code``). The SDK's own logger is
pinned to WARNING: at DEBUG it would log the request options, prompt included.
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import anthropic

AIErrorCode = Literal["timeout", "refused", "truncated", "empty", "provider_error"]

ANTHROPIC_BASE_URL = "https://api.anthropic.com"
# No SDK retry: a retried call could outlast the worker's job lease (``Settings`` checks the
# timeout against it); the job runner's own backoff retries a failed job.
AI_MAX_RETRIES = 0

# Set after ``import anthropic``, whose ``ANTHROPIC_LOG`` handling may have lowered it.
logging.getLogger("anthropic").setLevel(logging.WARNING)


@dataclass(frozen=True)
class AIRequest:
    system: str
    user: str
    json_schema: dict[str, Any]
    max_tokens: int = 16000


class AIProviderError(Exception):
    """A provider call failed; ``code`` is the only detail kept (never the provider's message)."""

    def __init__(self, code: AIErrorCode) -> None:
        super().__init__(code)
        self.code: AIErrorCode = code


class AIProvider(Protocol):
    name: str
    model_id: str

    async def complete(self, request: AIRequest) -> str: ...


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self,
        api_key: str,
        model: str,
        timeout: float,
        client: Any | None = None,
    ) -> None:
        self.model_id = model
        self._timeout = timeout
        self._client: Any = client or anthropic.AsyncAnthropic(
            api_key=api_key,
            auth_token=None,
            base_url=ANTHROPIC_BASE_URL,
            timeout=timeout,
            max_retries=AI_MAX_RETRIES,
        )

    async def complete(self, request: AIRequest) -> str:
        try:
            # The SDK applies ``timeout`` to each phase (connect, write, read); this bounds the
            # whole call, so it always ends before the runner cancels the job.
            async with asyncio.timeout(self._timeout):
                message = await self._client.messages.create(
                    model=self.model_id,
                    max_tokens=request.max_tokens,
                    system=request.system,
                    messages=[{"role": "user", "content": request.user}],
                    output_config={
                        "format": {"type": "json_schema", "schema": request.json_schema}
                    },
                )
        except (anthropic.APITimeoutError, TimeoutError):
            raise AIProviderError("timeout") from None
        except anthropic.APIError:
            raise AIProviderError("provider_error") from None
        stop_reason = getattr(message, "stop_reason", None)
        if stop_reason == "refusal":
            raise AIProviderError("refused")
        if stop_reason == "max_tokens":
            raise AIProviderError("truncated")
        for block in getattr(message, "content", None) or []:
            text = getattr(block, "text", None)
            if getattr(block, "type", None) == "text" and isinstance(text, str) and text.strip():
                return text
        raise AIProviderError("empty")
