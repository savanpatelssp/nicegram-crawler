import pytest

from nicegram_crawler.core.exceptions import CrawlerError
from nicegram_crawler.database.models import Release
from nicegram_crawler.intelligence.history import (
    compare_feature_parity,
    compare_release_dna,
    discover_features_from_release,
    generate_release_dna,
    record_feature_observation,
    record_security_finding,
    search_intelligence,
)


def _release(session, platform: str, version: str, *, url: str) -> Release:
    row = Release(
        platform=platform,
        version=version,
        source_url=url,
        artifact_url=None,
        artifact_sha256=None,
        artifact_size=None,
        metadata_json={"release_notes": f"{platform} version {version}"},
    )
    session.add(row)
    session.flush()
    return row


def test_release_dna_profiles_are_historical_and_comparable(session) -> None:
    _release(session, "android", "1.62.1", url="https://github.com/nicegram/releases/1.62.1")
    _release(session, "android", "1.64.0", url="https://github.com/nicegram/releases/1.64.0")

    first, created_first = generate_release_dna(session, platform="android", version="1.62.1")
    same, created_again = generate_release_dna(session, platform="android", version="1.62.1")
    second, created_second = generate_release_dna(session, platform="android", version="1.64.0")
    comparison = compare_release_dna(
        session, platform="android", version_a="1.62.1", version_b="1.64.0"
    )

    assert created_first is True and created_second is True
    assert created_again is False and same.id == first.id
    assert second.profile_json["artifact"]["status"] == "UNAVAILABLE"
    assert second.profile_json["inventory_status"] == "NOT_AVAILABLE"
    assert comparison["version_a"] == "1.62.1"
    assert comparison["version_b"] == "1.64.0"
    assert comparison["limitations"]


def test_feature_observations_are_evidence_linked_and_parity_stays_unknown_without_ios(
    session,
) -> None:
    _release(session, "android", "1.64.0", url="https://github.com/nicegram/releases/1.64.0")
    _release(session, "ios", "8.0.0", url="https://apps.apple.com/app/nicegram/id1608870673")
    android_ref = "https://github.com/nicegram/Nicegram-Android/commit/abc"
    ios_ref = "https://apps.apple.com/app/nicegram/id1608870673"

    android, created = record_feature_observation(
        session,
        feature_name="Multi Account Support",
        platform="android",
        version="1.64.0",
        lifecycle_state="ACTIVE",
        evidence_refs=[android_ref],
        confidence="CONFIRMED",
        detection_method="SOURCE_CODE",
    )
    duplicate, duplicate_created = record_feature_observation(
        session,
        feature_name="Multi Account Support",
        platform="android",
        version="1.64.0",
        lifecycle_state="ACTIVE",
        evidence_refs=[android_ref],
        confidence="CONFIRMED",
        detection_method="SOURCE_CODE",
    )
    first_parity = compare_feature_parity(session)

    assert created is True and duplicate_created is False and duplicate.id == android.id
    assert first_parity[0].classification == "UNKNOWN"
    with pytest.raises(CrawlerError, match="Evidence references"):
        record_feature_observation(
            session,
            feature_name="Unsupported claim",
            platform="android",
            version="1.64.0",
            lifecycle_state="REMOVED",
            evidence_refs=["file:///private/evidence"],
        )

    record_feature_observation(
        session,
        feature_name="Multi Account Support",
        platform="ios",
        version="8.0.0",
        lifecycle_state="ACTIVE",
        evidence_refs=[ios_ref],
        confidence="CONFIRMED",
        detection_method="SOURCE_CODE",
    )
    updated_parity = compare_feature_parity(session)
    assert len(updated_parity) == 1
    assert updated_parity[0].classification == "FEATURE_PARITY"
    assert updated_parity[0].confidence == "CONFIRMED"


def test_automatic_feature_discovery_requires_explicit_source_evidence(session) -> None:
    release = _release(
        session,
        "ios",
        "8.0.0",
        url="https://apps.apple.com/app/nicegram/id1608870673",
    )
    release.metadata_json = {
        "release_notes": "App stability improvements\nNew: Saved search filters"
    }

    discovered = discover_features_from_release(session, release)

    assert len(discovered) == 1
    assert discovered[0].feature_name == "Saved search filters"
    assert discovered[0].lifecycle_state == "DISCOVERED"
    assert discovered[0].confidence == "POSSIBLE"
    assert discovered[0].detection_method == "RELEASE_NOTES"
    assert discovered[0].evidence_refs == [release.source_url]


def test_security_findings_require_evidence_and_are_idempotent(session) -> None:
    _release(session, "android", "1.64.0", url="https://github.com/nicegram/releases/1.64.0")
    fields = {
        "platform": "android",
        "category": "PERMISSION_CHANGE",
        "severity": "MEDIUM",
        "status": "POTENTIAL_CONCERN",
        "confidence": "LIKELY",
        "explanation": "The release introduces an additional sensitive permission.",
        "recommendation": "Review its documented feature requirement.",
        "evidence_refs": ["https://github.com/nicegram/Nicegram-Android/commit/abc"],
        "version": "1.64.0",
    }
    finding, created = record_security_finding(session, **fields)
    duplicate, duplicate_created = record_security_finding(session, **fields)
    assert created is True and duplicate_created is False
    assert duplicate.id == finding.id
    with pytest.raises(CrawlerError, match="evidence reference"):
        record_security_finding(session, **{**fields, "evidence_refs": []})


def test_feature_removal_requires_prior_observation_and_confirmed_evidence(session) -> None:
    _release(session, "android", "1.62.1", url="https://github.com/nicegram/releases/1.62.1")
    _release(session, "android", "1.64.0", url="https://github.com/nicegram/releases/1.64.0")
    ref = "https://github.com/nicegram/Nicegram-Android/commit/abc"
    with pytest.raises(CrawlerError, match="previously observed feature"):
        record_feature_observation(
            session,
            feature_name="Saved messages",
            platform="android",
            version="1.62.1",
            lifecycle_state="REMOVED",
            evidence_refs=[ref],
            confidence="CONFIRMED",
        )
    record_feature_observation(
        session,
        feature_name="Saved messages",
        platform="android",
        version="1.62.1",
        lifecycle_state="ACTIVE",
        evidence_refs=[ref],
        confidence="CONFIRMED",
    )
    with pytest.raises(CrawlerError, match="REMOVED requires confirmed evidence"):
        record_feature_observation(
            session,
            feature_name="Saved messages",
            platform="android",
            version="1.64.0",
            lifecycle_state="REMOVED",
            evidence_refs=[ref],
            confidence="POSSIBLE",
        )
    removed, created = record_feature_observation(
        session,
        feature_name="Saved messages",
        platform="android",
        version="1.64.0",
        lifecycle_state="REMOVED",
        evidence_refs=[ref],
        confidence="CONFIRMED",
    )
    assert created is True
    assert removed.lifecycle_state == "REMOVED"


def test_intelligence_search_answers_from_stored_release_metadata(session) -> None:
    release = _release(
        session,
        "android",
        "1.64.0",
        url="https://github.com/nicegram/Nicegram-Android/releases/tag/1.64.0",
    )

    result = search_intelligence(session, "What changed in Android 1.64.0?")
    empty = search_intelligence(session, "security advisory for a nonexistent component")

    assert result.evidence_sufficient is True
    assert result.answer_json["mode"] == "DETERMINISTIC_DATABASE_SEARCH"
    assert result.answer_json["matches"][0]["version"] == release.version
    assert release.source_url in result.evidence_refs
    assert empty.evidence_sufficient is False
    assert "insufficient" in empty.answer.lower()
