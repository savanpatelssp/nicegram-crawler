import pytest

from nicegram_crawler.core.exceptions import EvidenceValidationError
from nicegram_crawler.database.models import ChangelogReport, Release
from nicegram_crawler.intelligence.changelog import generate_changelog, persist_changelog
from nicegram_crawler.intelligence.evidence import (
    AnalysisResponse,
    provider_json_schema,
    validate_analysis,
)


def test_analysis_requires_evidence_for_confirmed_claim() -> None:
    valid = validate_analysis(
        {
            "summary": "A public artifact changed.",
            "claims": [
                {
                    "statement": "The artifact changed.",
                    "certainty": "CONFIRMED",
                    "evidence_ids": ["e1"],
                }
            ],
            "evidence": [{"id": "e1", "description": "SHA-256 differs."}],
        }
    )
    assert valid.claims[0].evidence_ids == ["e1"]
    with pytest.raises(EvidenceValidationError, match="evidence validation"):
        validate_analysis(
            {
                "summary": "Unsupported claim.",
                "claims": [{"statement": "A feature was added.", "certainty": "CONFIRMED"}],
                "evidence": [],
            }
        )


def test_analysis_rejects_unknown_evidence_reference() -> None:
    with pytest.raises(EvidenceValidationError):
        validate_analysis(
            {
                "summary": "Claim.",
                "claims": [
                    {"statement": "Claim.", "certainty": "POTENTIAL", "evidence_ids": ["missing"]}
                ],
                "evidence": [],
            }
        )


def test_dependency_update_alone_cannot_be_confirmed_as_a_user_feature() -> None:
    with pytest.raises(EvidenceValidationError, match="Dependency or build evidence"):
        validate_analysis(
            {
                "summary": "A library was updated.",
                "claims": [
                    {
                        "claim_id": "c1",
                        "statement": "A new user feature was added.",
                        "classifications": ["NEW_FEATURE"],
                        "confidence": "CONFIRMED",
                        "verification_status": "UNVERIFIED",
                        "explanation": "Only dependency metadata changed.",
                        "evidence_ids": ["e1"],
                    }
                ],
                "evidence": [
                    {
                        "id": "e1",
                        "description": "Gradle version catalog changed",
                        "kind": "dependency_update",
                    }
                ],
            }
        )


def test_report_omits_claims_without_evidence_and_marks_security_limits() -> None:
    analysis = AnalysisResponse.model_validate(
        {
            "summary": "An unsupported summary that must not be published.",
            "claims": [
                {
                    "claim_id": "supported",
                    "statement": "A Kotlin source file changed.",
                    "classifications": ["INTERNAL_REFACTOR"],
                    "confidence": "MEDIUM",
                    "evidence_ids": ["e1"],
                },
                {
                    "claim_id": "unsupported",
                    "statement": "A new feature launched for every user.",
                    "classifications": ["NEW_FEATURE"],
                    "confidence": "UNKNOWN",
                    "evidence_ids": [],
                },
            ],
            "evidence": [{"id": "e1", "description": "A tracked Kotlin file changed."}],
        }
    )
    reports = generate_changelog("1.0", "1.1", analysis)
    ios_report = generate_changelog("7.9", "8.0", analysis, platform="ios")
    assert "A Kotlin source file changed." in reports.technical_markdown
    assert "A new feature launched" not in reports.technical_markdown
    assert "unsupported summary" not in reports.user_friendly_markdown
    assert "No confirmed vulnerability fix" in reports.security_markdown
    assert len(reports.report_json["claims"]) == 1
    assert reports.report_json["unpublished_claim_count"] == 1
    assert ios_report.report_json["platform"] == "ios"
    assert ios_report.user_friendly_markdown.startswith("# Nicegram iOS 8.0")


def test_provider_schema_is_closed_and_fully_required() -> None:
    schema = provider_json_schema()
    assert "$defs" not in schema
    assert schema["required"] == ["summary", "claims", "evidence"]
    claims = schema["properties"]["claims"]["items"]
    assert claims["additionalProperties"] is False
    assert set(claims["required"]) == set(claims["properties"])


def test_changelog_report_is_persisted_with_release_history(session) -> None:
    release = Release(platform="android", version="2.0")
    session.add(release)
    session.commit()
    analysis = AnalysisResponse.model_validate(
        {
            "summary": "The model summary is not trusted in a report.",
            "claims": [
                {
                    "claim_id": "claim-1",
                    "statement": "The release tag changed.",
                    "classifications": ["UNKNOWN"],
                    "confidence": "CONFIRMED",
                    "verification_status": "EVIDENCE_LINKED",
                    "evidence_ids": ["e1"],
                }
            ],
            "evidence": [{"id": "e1", "description": "Release tag in GitHub API."}],
        }
    )
    artifacts = generate_changelog("1.9", "2.0", analysis)
    report = persist_changelog(session, release.id, None, artifacts)
    session.commit()
    stored = session.get(ChangelogReport, report.id)
    assert stored is not None
    assert stored.status == "EVIDENCE_LINKED"
    assert stored.evidence_count == 1
    assert "The model summary" not in stored.markdown_content
