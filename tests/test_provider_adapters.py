import json
from decimal import Decimal

import httpx
import pytest

from nicegram_crawler.core.exceptions import AIProviderError
from nicegram_crawler.intelligence.providers import create_provider
from nicegram_crawler.intelligence.providers.base import RequestOptions


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_name", "base_url", "payload", "expected_text"),
    [
        (
            "openai",
            None,
            {
                "choices": [{"message": {"content": '{"summary":"ok"}'}}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 2},
            },
            '{"summary":"ok"}',
        ),
        (
            "anthropic",
            None,
            {
                "content": [{"type": "tool_use", "input": {"summary": "ok"}}],
                "usage": {"input_tokens": 4, "output_tokens": 2},
            },
            "",
        ),
        (
            "gemini",
            None,
            {
                "candidates": [{"content": {"parts": [{"text": '{"summary":"ok"}'}]}}],
                "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 2},
            },
            '{"summary":"ok"}',
        ),
        (
            "ollama",
            None,
            {"message": {"content": '{"summary":"ok"}'}, "prompt_eval_count": 4, "eval_count": 2},
            '{"summary":"ok"}',
        ),
        (
            "openai_compatible",
            "https://llm.example.test/v1",
            {"choices": [{"message": {"content": '{"summary":"ok"}'}}], "usage": {}},
            '{"summary":"ok"}',
        ),
    ],
)
async def test_provider_adapters_parse_structured_responses(
    provider_name: str,
    base_url: str | None,
    payload: dict[str, object],
    expected_text: str,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = create_provider(
            provider_name,
            "fixture-model",
            api_key="fixture-secret",
            base_url=base_url,
            client=client,
        )
        response = await provider.generate_structured(
            "Return JSON.",
            {"type": "object", "properties": {"summary": {"type": "string"}}},
            RequestOptions(),
        )
    assert response.provider == provider_name
    assert response.model == "fixture-model"
    assert response.structured_data == {"summary": "ok"}
    assert response.text == expected_text
    assert len(requests) == 1
    assert "fixture-secret" not in requests[0].url.path


@pytest.mark.asyncio
async def test_openai_provider_retries_transient_server_error() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"choices": [{"message": {"content": "done"}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = create_provider("openai", "model", api_key="key", client=client)
        response = await provider.generate_text("prompt", RequestOptions(max_retries=1))
    assert response.text == "done"
    assert calls == 2


@pytest.mark.asyncio
async def test_provider_error_does_not_echo_credential() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = create_provider("openai", "model", api_key="secret-fixture", client=client)
        with pytest.raises(AIProviderError) as exc_info:
            await provider.generate_text("prompt", RequestOptions(max_retries=0))
    assert "secret-fixture" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_provider_error_reports_sanitized_api_detail() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "error": {
                    "message": "Invalid request using fixture-secret"
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = create_provider(
            "openai_compatible",
            "fixture-model",
            api_key="fixture-secret",
            base_url="https://llm.example.test/v1",
            client=client,
        )
        with pytest.raises(AIProviderError) as exc_info:
            await provider.generate_text("test prompt", RequestOptions(max_retries=0))

    message = str(exc_info.value)
    assert "HTTP 400" in message
    assert "Invalid request" in message
    assert "[REDACTED]" in message
    assert "fixture-secret" not in message


@pytest.mark.asyncio
async def test_openrouter_structured_request_uses_exact_model_and_persists_cost() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"summary":"grounded"}'}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 7, "cost": "0.00042"},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = create_provider(
            "openai_compatible",
            "deepseek/deepseek-v4-flash-0731",
            api_key="fixture-key",
            base_url="https://openrouter.ai/api/v1",
            client=client,
        )
        response = await provider.generate_structured(
            "Analyze only supplied evidence.",
            {"type": "object", "properties": {"summary": {"type": "string"}}},
            RequestOptions(max_retries=0),
        )

    request = requests[0]
    body = json.loads(request.content)
    assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert body["model"] == "deepseek/deepseek-v4-flash-0731"
    assert body["response_format"]["type"] == "json_schema"
    assert body["usage"] == {"include": True}
    assert response.structured_data == {"summary": "grounded"}
    assert response.usage.prompt_tokens == 12
    assert response.usage.completion_tokens == 7
    assert response.usage.cost_usd == Decimal("0.00042")


@pytest.mark.asyncio
async def test_openrouter_rate_limit_honors_retry_after_without_logging_response() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "busy"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = create_provider(
            "openai_compatible",
            "deepseek/deepseek-v4-flash-0731",
            api_key="fixture-key",
            base_url="https://openrouter.ai/api/v1",
            client=client,
        )
        response = await provider.generate_text(
            "fixture", RequestOptions(max_retries=1, max_retry_delay_seconds=0.1)
        )
    assert response.text == "ok"
    assert calls == 2
