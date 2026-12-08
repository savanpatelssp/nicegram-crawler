from nicegram_crawler.intelligence.investigation import _normalize_provider_payload


def test_normalize_provider_payload_fills_defaults():
    payload = {
        "summary": "ok",
        "claims": [
            {
                "statement": "something changed",
                "confidence": "high",
                "evidence_ids": ["1", 2, None],
            }
        ],
        "evidence": [{"id": 1, "description": "d"}],
    }
    normalized = _normalize_provider_payload(payload)
    claim = normalized["claims"][0]
    assert claim["claim_id"] == "claim-1"
    assert claim["confidence"] == "HIGH"
    assert claim["verification_status"] == "UNVERIFIED"
    assert claim["classifications"] == ["UNKNOWN"]
    assert claim["evidence_ids"] == ["1", "2"]
    assert normalized["evidence"][0]["id"] == "1"
    assert normalized["evidence"][0]["kind"] == "unknown"


def test_normalize_provider_payload_keeps_only_string_ids():
    payload = {
        "summary": "ok",
        "claims": [{"statement": "x", "evidence_ids": ["real-id", {"bad": "obj"}]}],
        "evidence": [],
    }
    normalized = _normalize_provider_payload(payload)
    assert normalized["claims"][0]["evidence_ids"] == ["real-id"]

