"""Contracts for the distinct Crawl AI investigation stages."""

from typing import Protocol

from nicegram_crawler.changes.models import ChangeEvent
from nicegram_crawler.intelligence.evidence import AnalysisResponse, EvidenceItem


class ChangeClassifier(Protocol):
    async def classify(self, event: ChangeEvent) -> str: ...


class ContextBuilder(Protocol):
    def build(self, event: ChangeEvent, evidence: list[EvidenceItem]) -> str: ...


class FeatureInvestigator(Protocol):
    async def investigate(self, context: str) -> AnalysisResponse: ...


class EvidenceCollector(Protocol):
    async def collect(self, event: ChangeEvent) -> list[EvidenceItem]: ...


class ReleaseCorrelator(Protocol):
    async def correlate(self, event: ChangeEvent, evidence: list[EvidenceItem]) -> str | None: ...


class ChangelogGenerator(Protocol):
    async def generate(self, analysis: AnalysisResponse) -> list[str]: ...


class FactVerifier(Protocol):
    def verify(self, analysis: AnalysisResponse) -> AnalysisResponse: ...
