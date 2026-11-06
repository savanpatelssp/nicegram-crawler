"""Explicit collector registration, keyed by validated source type."""

from nicegram_crawler.core.config.settings import SourceConfig
from nicegram_crawler.core.exceptions import SourceError
from nicegram_crawler.monitoring.collectors.app_store import AppStoreCollector
from nicegram_crawler.monitoring.collectors.base import Collector
from nicegram_crawler.monitoring.collectors.github import GitHubCollector
from nicegram_crawler.monitoring.collectors.website import WebsiteCollector


class CollectorRegistry:
    def __init__(
        self,
        *,
        request_timeout_seconds: float = 20,
        max_github_pages: int = 3,
    ) -> None:
        self._collectors: dict[str, Collector] = {
            "github_repository": GitHubCollector(
                timeout_seconds=request_timeout_seconds,
                max_pages=max_github_pages,
            ),
            "website": WebsiteCollector(timeout_seconds=request_timeout_seconds),
            "app_store": AppStoreCollector(timeout_seconds=request_timeout_seconds),
        }

    def register(self, collector_type: str, collector: Collector) -> None:
        if not collector_type.strip():
            raise ValueError("Collector type cannot be blank.")
        self._collectors[collector_type] = collector

    def for_source(self, source: SourceConfig) -> Collector:
        try:
            return self._collectors[source.collector_type]
        except KeyError as exc:
            raise SourceError(
                f"No collector registered for type {source.collector_type!r}."
            ) from exc
