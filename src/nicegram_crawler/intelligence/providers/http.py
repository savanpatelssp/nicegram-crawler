"""Provider adapters implemented with official JSON HTTP APIs and no SDK dependency."""

import asyncio
import json
import math
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from nicegram_crawler.core.exceptions import AIProviderError
from nicegram_crawler.intelligence.providers.base import (
    ProviderResponse,
    RequestOptions,
    TokenUsage,
)


class JSONHTTPProvider(ABC):
    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not model.strip():
            raise ValueError("AI provider model cannot be blank.")
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/") if base_url else None
        self.client = client

    @property
    @abstractmethod
    def provider_id(self) -> str: ...

    @property
    def model_id(self) -> str:
        return self.model

    @abstractmethod
    def _request(
        self, prompt: str, schema: dict[str, object] | None
    ) -> tuple[str, dict[str, str], dict[str, Any]]: ...

    @abstractmethod
    def _extract(
        self, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None, TokenUsage]: ...

    async def generate_text(self, prompt: str, options: RequestOptions) -> ProviderResponse:
        return await self._generate(prompt, None, options)

    async def generate_structured(
        self, prompt: str, schema: dict[str, object], options: RequestOptions
    ) -> ProviderResponse:
        return await self._generate(prompt, schema, options)

    async def _generate(
        self, prompt: str, schema: dict[str, object] | None, options: RequestOptions
    ) -> ProviderResponse:
        url, headers, request_body = self._request(prompt, schema)
        client = self.client
        owns_client = client is None
        if client is None:
            client = httpx.AsyncClient(timeout=httpx.Timeout(options.timeout_seconds))
        try:
            last_error: Exception | None = None
            for attempt in range(options.max_retries + 1):
                try:
                    async with asyncio.timeout(options.timeout_seconds):
                        response = await client.post(url, headers=headers, json=request_body)
                    if response.status_code in {408, 425, 429} or response.status_code >= 500:
                        if attempt < options.max_retries:
                            await asyncio.sleep(
                                _retry_delay(
                                    response.headers.get("retry-after"),
                                    attempt,
                                    options.max_retry_delay_seconds,
                                )
                            )
                            continue
                    if response.status_code >= 400:
                        detail = ""
                        failed_generation = None
                        try:
                            error_payload = response.json()
                            error = error_payload.get("error")
                            if isinstance(error, dict):
                                candidate = (
                                    error.get("message")
                                    or error.get("code")
                                    or error.get("type")
                                )
                                fg = error.get("failed_generation")
                                if isinstance(fg, str):
                                    failed_generation = fg
                            elif isinstance(error, str):
                                candidate = error
                            else:
                                candidate = error_payload.get("message")
                            if isinstance(error_payload.get("failed_generation"), str):
                                failed_generation = error_payload["failed_generation"]

                            if isinstance(candidate, str):
                                detail = " ".join(candidate.split())
                                if self.api_key:
                                    detail = detail.replace(self.api_key, "[REDACTED]")
                                detail = detail[:400]
                        except ValueError:
                            pass

                        # Groq sometimes returns 400 for malformed model JSON; retry once.
                        if (
                            response.status_code == 400
                            and attempt < options.max_retries
                            and "validate json" in detail.lower()
                        ):
                            await asyncio.sleep(
                                _retry_delay(None, attempt, options.max_retry_delay_seconds)
                            )
                            continue
                        if (
                            failed_generation
                            and schema is not None
                            and attempt < options.max_retries
                        ):
                            # Groq may return failed_generation for malformed JSON; retry once.

                            await asyncio.sleep(
                                _retry_delay(None, attempt, options.max_retry_delay_seconds)
                            )
                            continue

                        suffix = f": {detail}" if detail else ""
                        raise AIProviderError(
                            f"{self.provider_id} returned HTTP "
                            f"{response.status_code}{suffix}."
                        )
                    payload = response.json()
                    if not isinstance(payload, dict):
                        raise AIProviderError(
                            f"{self.provider_id} returned an unexpected response shape."
                        )
                    if payload.get("error") is not None:
                        raise AIProviderError(f"{self.provider_id} returned an API error result.")
                    text, structured, usage = self._extract(payload)
                    if schema is not None and structured is None:
                        try:
                            structured_value = json.loads(text)
                        except json.JSONDecodeError as exc:
                            raise AIProviderError(
                                f"{self.provider_id} did not return valid JSON."
                            ) from exc
                        if not isinstance(structured_value, dict):
                            raise AIProviderError(
                                f"{self.provider_id} structured output was not an object."
                            )
                        structured = structured_value
                    return ProviderResponse(self.provider_id, self.model, text, structured, usage)
                except (httpx.HTTPError, ValueError, TimeoutError, AIProviderError) as exc:
                    last_error = exc
                    if isinstance(exc, AIProviderError) or attempt >= options.max_retries:
                        raise
                    await asyncio.sleep(
                        _retry_delay(None, attempt, options.max_retry_delay_seconds)
                    )
            raise AIProviderError(
                f"{self.provider_id} request failed ({type(last_error).__name__})."
            )
        except AIProviderError:
            raise
        except Exception as exc:
            raise AIProviderError(
                f"{self.provider_id} request failed ({type(exc).__name__})."
            ) from exc
        finally:
            if owns_client:
                await client.aclose()


class OpenAIProvider(JSONHTTPProvider):
    @property
    def provider_id(self) -> str:
        return "openai"

    def _request(
        self, prompt: str, schema: dict[str, object] | None
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
        }
        if schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "crawl_ai_analysis", "strict": True, "schema": schema},
            }
        return f"{self.base_url or 'https://api.openai.com/v1'}/chat/completions", headers, body

    def _extract(self, payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None, TokenUsage]:
        choices = payload.get("choices", [])
        message = choices[0].get("message", {}) if choices and isinstance(choices[0], dict) else {}
        text = message.get("content", "") if isinstance(message, dict) else ""
        if isinstance(text, list):
            text = "".join(str(part.get("text", "")) for part in text if isinstance(part, dict))
        usage = payload.get("usage", {})
        return (
            str(text),
            None,
            TokenUsage(
                _int(usage.get("prompt_tokens")),
                _int(usage.get("completion_tokens")),
                _decimal(usage.get("cost")),
            ),
        )


class OpenAICompatibleProvider(OpenAIProvider):
    @property
    def provider_id(self) -> str:
        return "openai_compatible"

    def _request(
        self, prompt: str, schema: dict[str, object] | None
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        url, headers, body = super()._request(prompt, schema)
        if self.base_url == "https://openrouter.ai/api/v1":
            body["usage"] = {"include": True}
        # Groq free tier can be strict/fragile with json_schema; prefer json_object and
        # enforce schema via prompt+validation. Keeps requests within free-tier behavior.
        if schema is not None and self.base_url and "api.groq.com" in self.base_url:
            body["response_format"] = {"type": "json_object"}
            body.setdefault("messages", [])
            body["messages"] = [
                {
                    "role": "system",
                    "content": (
                        "Return ONLY a valid JSON object matching this schema. "
                        "No markdown, no extra keys. Schema: "
                        + json.dumps(schema, ensure_ascii=False)
                    ),
                },
                *body["messages"],
            ]
        return url, headers, body


class AnthropicProvider(JSONHTTPProvider):
    @property
    def provider_id(self) -> str:
        return "anthropic"

    def _request(
        self, prompt: str, schema: dict[str, object] | None
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        headers = {"anthropic-version": "2023-06-01"}
        if self.api_key:
            headers["x-api-key"] = self.api_key
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 4096,
            "messages": [{"role": "user", "content": prompt}],
        }
        if schema is not None:
            body["tools"] = [
                {
                    "name": "crawl_ai_analysis",
                    "description": "Return validated evidence-linked analysis.",
                    "input_schema": schema,
                }
            ]
            body["tool_choice"] = {"type": "tool", "name": "crawl_ai_analysis"}
        return f"{self.base_url or 'https://api.anthropic.com/v1'}/messages", headers, body

    def _extract(self, payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None, TokenUsage]:
        content = payload.get("content", [])
        text_parts: list[str] = []
        structured = None
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                text_parts.append(str(block.get("text", "")))
            if block.get("type") == "tool_use" and isinstance(block.get("input"), dict):
                structured = block["input"]
        usage = payload.get("usage", {})
        return (
            "\n".join(text_parts),
            structured,
            TokenUsage(_int(usage.get("input_tokens")), _int(usage.get("output_tokens"))),
        )


class GeminiProvider(JSONHTTPProvider):
    @property
    def provider_id(self) -> str:
        return "gemini"

    def _request(
        self, prompt: str, schema: dict[str, object] | None
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        headers = {"x-goog-api-key": self.api_key} if self.api_key else {}
        body: dict[str, Any] = {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}
        if schema is not None:
            body["generationConfig"] = {
                "responseMimeType": "application/json",
                "responseSchema": schema,
            }
        root = self.base_url or "https://generativelanguage.googleapis.com/v1beta"
        return f"{root}/models/{self.model}:generateContent", headers, body

    def _extract(self, payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None, TokenUsage]:
        candidates = payload.get("candidates", [])
        content = (
            candidates[0].get("content", {})
            if candidates and isinstance(candidates[0], dict)
            else {}
        )
        parts = content.get("parts", []) if isinstance(content, dict) else []
        text = "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))
        usage = payload.get("usageMetadata", {})
        return (
            text,
            None,
            TokenUsage(
                _int(usage.get("promptTokenCount")), _int(usage.get("candidatesTokenCount"))
            ),
        )


class OllamaProvider(JSONHTTPProvider):
    @property
    def provider_id(self) -> str:
        return "ollama"

    def _request(
        self, prompt: str, schema: dict[str, object] | None
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
        }
        if schema is not None:
            body["format"] = schema
        return f"{self.base_url or 'http://localhost:11434/api'}/chat", {}, body

    def _extract(self, payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None, TokenUsage]:
        message = payload.get("message", {})
        text = message.get("content", "") if isinstance(message, dict) else ""
        return (
            str(text),
            None,
            TokenUsage(_int(payload.get("prompt_eval_count")), _int(payload.get("eval_count"))),
        )


def create_provider(
    provider: str,
    model: str,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> JSONHTTPProvider:
    normalized = provider.lower().replace("-", "_")
    providers: dict[str, type[JSONHTTPProvider]] = {
        "openai": OpenAIProvider,
        "openai_compatible": OpenAICompatibleProvider,
        "anthropic": AnthropicProvider,
        "gemini": GeminiProvider,
        "ollama": OllamaProvider,
    }
    try:
        adapter = providers[normalized]
    except KeyError as exc:
        raise AIProviderError(f"Unsupported AI provider: {provider}.") from exc
    return adapter(model, api_key, base_url=base_url, client=client)


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and value >= 0 else None


def _decimal(value: Any) -> Decimal | None:
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() and parsed >= 0 else None


def _retry_delay(retry_after: str | None, attempt: int, maximum: float) -> float:
    delay: float | None = None
    if retry_after:
        try:
            delay = max(0.0, float(retry_after))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(retry_after)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=UTC)
                delay = max(0.0, (retry_at - datetime.now(UTC)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                delay = None
    if delay is None or not math.isfinite(delay):
        delay = min(4.0, 0.25 * (2**attempt))
    return min(delay, maximum)
