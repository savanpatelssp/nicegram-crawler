"""Collectors for public GitHub repositories and web pages."""

from nicegram_crawler.monitoring.collectors.app_store import AppStoreCollector
from nicegram_crawler.monitoring.collectors.base import CollectedDocument, Collector
from nicegram_crawler.monitoring.collectors.github import GitHubCollector
from nicegram_crawler.monitoring.collectors.registry import CollectorRegistry
from nicegram_crawler.monitoring.collectors.website import WebsiteCollector

__all__ = [
    "CollectedDocument",
    "Collector",
    "CollectorRegistry",
    "AppStoreCollector",
    "GitHubCollector",
    "WebsiteCollector",
]
