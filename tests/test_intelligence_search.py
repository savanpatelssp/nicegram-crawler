import asyncio
import json
from decimal import Decimal

import pytest

from nicegram_crawler.core.exceptions import EvidenceValidationError
from nicegram_crawler.database.models import Release
from nicegram_crawler.intelligence.history import search_intelligence
from nicegram_crawler.intelligence.providers.base import (
    ProviderResponse,
    RequestOptions,
    TokenUsage,
)
from nicegram_crawler.intelligence.search import synthesize_search_query


class CitingProvider:
    provider_id = "fixture"
    model_id = "fixture-model"

    def __init__(self, *, unknown_reference: bool = False) -> None:
        self.unknown_reference = unknown_reference
        self.prompt = ""

    async def generate_text(self, prompt: str, options: RequestOptions) -> ProviderResponse:
        raise AssertionError("Structured search synthesis is expected.")

    async def generate_structured(
        self, prompt: str, schema: dict[str, object], options: RequestOptions
    ) -> ProviderResponse:
        self.prompt = prompt
        context = json.loads(prompt)
        evidence_id = (
            "invented-reference"
            if self.unknown_reference
            else context["retrieved_evidence"][0]["id"]
        )
        return ProviderResponse(
            provider=self.provider_id,
            model=self.model_id,
            structured_data={
                "summary": "This free summary is not displayed as a fact.",
                "claims": [
                    {
                        "claim_id": "claim-1",
                        "statement": "A stored Android release record exists for version 1.64.0.",
                        "classifications": ["UNKNOWN"],
                        "confidence": "MEDIUM",
                        "verification_status": "EVIDENCE_LINKED",
                        "explanation": "The persisted release metadata includes this version.",
                        "evidence_ids": [evidence_id],
                    }
                ],
                "evidence": [{"id": evidence_id, "description": "provider-authored text"}],
            },
            usage=TokenUsage(10, 15, Decimal("0.0001")),
        )


def test_ai_search_synthesis_uses_only_retrieved_citations(session) -> None:
    release = Release(
        platform="android",
        version="1.64.0",
        source_url="https://github.com/nicegram/Nicegram-Android/releases/tag/1.64.0",
    )
    session.add(release)
    session.flush()
    query = search_intelligence(session, "Android 1.64.0")
    provider = CitingProvider()

    result = asyncio.run(
        synthesize_search_query(query, provider, options=RequestOptions(max_retries=0))
    )

    claim = result.answer_json["claims"][0]
    evidence = result.answer_json["evidence"][0]
    assert result.evidence_sufficient is True
    assert claim["evidence_ids"] == [evidence["id"]]
    assert evidence["source_uri"] == release.source_url
    assert evidence["description"] != "provider-authored text"
    assert evidence["id"] in result.answer
    assert result.answer_json["usage"]["cost_usd"] == "0.0001"
    assert len(provider.prompt) <= 60_000
    assert "This free summary is not displayed" not in result.answer


def test_ai_search_rejects_evidence_outside_the_retrieved_set(session) -> None:
    session.add(
        Release(
            platform="android",
            version="1.64.0",
            source_url="https://github.com/nicegram/Nicegram-Android/releases/tag/1.64.0",
        )
    )
    session.flush()
    query = search_intelligence(session, "Android 1.64.0")

    with pytest.raises(EvidenceValidationError, match="outside the retrieved set"):
        asyncio.run(synthesize_search_query(query, CitingProvider(unknown_reference=True)))
