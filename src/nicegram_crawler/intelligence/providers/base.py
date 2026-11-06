"""Typed asynchronous AI provider contract, independent of vendors."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True, slots=True)
class RequestOptions:
    timeout_seconds: float = 30.0
    max_retries: int = 2
    max_retry_delay_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0 or self.timeout_seconds > 600:
            raise ValueError("timeout_seconds must be between 0 and 600.")
        if self.max_retries < 0 or self.max_retries > 10:
            raise ValueError("max_retries must be between 0 and 10.")
        if self.max_retry_delay_seconds < 0 or self.max_retry_delay_seconds > 300:
            raise ValueError("max_retry_delay_seconds must be between 0 and 300.")


@dataclass(frozen=True, slots=True)
class TokenUsage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost_usd: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    provider: str
    model: str
    text: str | None = None
    structured_data: dict[str, object] | None = None
    usage: TokenUsage = TokenUsage()


class AIProvider(Protocol):
    """Adapter contract. Implementations must enforce timeout and bounded retry options."""

    @property
    def provider_id(self) -> str: ...

    @property
    def model_id(self) -> str: ...

    async def generate_text(self, prompt: str, options: RequestOptions) -> ProviderResponse: ...

    async def generate_structured(
        self, prompt: str, schema: dict[str, object], options: RequestOptions
    ) -> ProviderResponse: ...
