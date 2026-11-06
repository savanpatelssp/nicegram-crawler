"""Collector contracts and normalized observation model."""

from dataclasses import dataclass, field
from typing import Any, Protocol

from nicegram_crawler.core.config.settings import SourceConfig


@dataclass(frozen=True, slots=True)
class CollectedDocument:
    """A normalized, JSON-serializable source observation and its HTTP cache."""

    data: dict[str, Any]
    cache: dict[str, dict[str, Any]] = field(default_factory=dict)
    version: str | None = None
    mime_type: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class Collector(Protocol):
    async def collect(
        self, source: SourceConfig, previous: dict[str, Any] | None = None
    ) -> CollectedDocument: ...
