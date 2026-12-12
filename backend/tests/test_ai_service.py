"""AIService and the Anthropic adapter: a stub client stands in for the SDK, never the network."""

import asyncio
import io
import logging
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.core.logging import configure_logging
from app.services.ai.providers import AIProviderError, AIRequest, AnthropicProvider
from app.services.ai.service import AIService, build_ai_service

REQUEST = AIRequest(system="sys", user="usr", json_schema={"type": "object"})


class StubClient:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(create=self._create)
        self._response = response
        self._error = error

    async def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return self._response


def _reply(text: str | None = '{"ok": true}', stop_reason: str = "end_turn") -> Any:
    content = [] if text is None else [SimpleNamespace(type="text", text=text)]
    return SimpleNamespace(stop_reason=stop_reason, content=content)


def _provider(client: StubClient) -> AnthropicProvider:
    return AnthropicProvider("key", "claude-opus-5-5", 30, client=client)


async def test_text_comes_back_and_the_request_is_shaped() -> None:
    client = StubClient(_reply())
    outcome = await AIService(_provider(client)).complete(REQUEST)

    assert outcome is not None
    assert outcome.text == '{"ok": true}'
    assert outcome.error_code is None
    assert (outcome.provider, outcome.model_id) == ("anthropic", "claude-opus-5-5")
    (call,) = client.calls
    assert call["model"] == "claude-opus-5-5"
    assert call["system"] == "sys"
    assert call["messages"] == [{"role": "user", "content": "usr"}]
    assert call["max_tokens"] == 16000
    assert call["output_config"] == {
        "format": {"type": "json_schema", "schema": {"type": "object"}}
    }
    assert "thinking" not in call


@pytest.mark.parametrize(
    ("client", "code"),
    [
        (
            StubClient(
                error=anthropic.APITimeoutError(request=httpx2.Request("POST", "https://x"))
            ),
            "timeout",
        ),
        (StubClient(_reply(None, "refusal")), "refused"),
        (StubClient(_reply("partial", "max_tokens")), "truncated"),
        (StubClient(_reply(None)), "empty"),
        (
            StubClient(
                error=anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x"))
            ),
            "provider_error",
        ),
        (StubClient(error=RuntimeError("secret detail")), "provider_error"),
    ],
)
async def test_provider_failures_become_reason_codes(client: StubClient, code: str) -> None:
    outcome = await AIService(_provider(client)).complete(REQUEST)

    assert outcome is not None
    assert outcome.text is None
    assert outcome.error_code == code


async def test_the_adapter_raises_a_coded_error() -> None:
    with pytest.raises(AIProviderError) as raised:
        await _provider(StubClient(_reply(None))).complete(REQUEST)
    assert raised.value.code == "empty"


@pytest.mark.parametrize("key", [None, "", "   "])
async def test_no_key_disables_ai_and_builds_no_client(
    key: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("no client may be built")

    monkeypatch.setattr(anthropic, "AsyncAnthropic", boom)
    settings = Settings(_env_file=None, site_origin="http://localhost:3000", ai_api_key=key)  # type: ignore[arg-type]

    service = build_ai_service(settings)

    assert service.enabled is False
    assert await service.complete(REQUEST) is None


def test_a_key_enables_ai_and_never_shows_in_repr() -> None:
    settings = Settings(
        _env_file=None, site_origin="http://localhost:3000", ai_api_key=SecretStr("sk-ant-xyz")
    )

    assert build_ai_service(settings).enabled is True
    assert "sk-ant-xyz" not in repr(settings)


def test_the_sdk_client_ignores_anthropic_environment_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://proxy.invalid")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "stray-token")

    client = AnthropicProvider("key", "claude-opus-5-5", 30)._client

    assert str(client.base_url).startswith("https://api.anthropic.com")
    assert client.auth_token is None
    assert client.max_retries == 0


def test_debug_logging_never_lets_the_sdk_log_the_prompt() -> None:
    configure_logging("DEBUG", stream=io.StringIO())
    try:
        for name in ("anthropic", "httpx", "httpx2", "httpcore"):
            assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING, name
    finally:
        configure_logging("INFO", stream=io.StringIO())


async def test_a_call_slower_than_the_timeout_overall_is_a_timeout() -> None:
    class SlowClient(StubClient):
        async def _create(self, **kwargs: Any) -> Any:
            await asyncio.sleep(10)

    provider = AnthropicProvider("key", "claude-opus-5-5", 0.05, client=SlowClient())

    with pytest.raises(AIProviderError) as error:
        await provider.complete(REQUEST)
    assert error.value.code == "timeout"
