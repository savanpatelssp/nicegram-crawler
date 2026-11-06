"""Evidence-linked AI output schemas and fact-safety validation."""

from enum import StrEnum
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from nicegram_crawler.core.exceptions import EvidenceValidationError


class ClaimCertainty(StrEnum):
    CONFIRMED = "CONFIRMED"
    STRONGLY_SUPPORTED = "STRONGLY_SUPPORTED"
    POTENTIAL = "POTENTIAL"
    UNKNOWN = "UNKNOWN"


class ClaimConfidence(StrEnum):
    CONFIRMED = "CONFIRMED"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    UNKNOWN = "UNKNOWN"


class VerificationStatus(StrEnum):
    UNVERIFIED = "UNVERIFIED"
    EVIDENCE_LINKED = "EVIDENCE_LINKED"
    VERIFIED = "VERIFIED"


class ChangeClassification(StrEnum):
    NEW_FEATURE = "NEW_FEATURE"
    FEATURE_IMPROVEMENT = "FEATURE_IMPROVEMENT"
    BUG_FIX = "BUG_FIX"
    FEATURE_REMOVAL = "FEATURE_REMOVAL"
    UI_CHANGE = "UI_CHANGE"
    SECURITY_CHANGE = "SECURITY_CHANGE"
    PERFORMANCE_CHANGE = "PERFORMANCE_CHANGE"
    DEPENDENCY_UPDATE = "DEPENDENCY_UPDATE"
    INTERNAL_REFACTOR = "INTERNAL_REFACTOR"
    TRANSLATION_CHANGE = "TRANSLATION_CHANGE"
    BUILD_CHANGE = "BUILD_CHANGE"
    RESOURCE_CHANGE = "RESOURCE_CHANGE"
    UNKNOWN = "UNKNOWN"


class EvidenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    description: str
    source_uri: str | None = None
    sha256: str | None = None
    excerpt: str | None = None
    kind: str = "unknown"


class AnalysisClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str = Field(default_factory=lambda: str(uuid4()))
    statement: str = Field(min_length=1, max_length=2000)
    classifications: list[ChangeClassification] = Field(default_factory=list)
    confidence: ClaimConfidence = ClaimConfidence.UNKNOWN
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    explanation: str = Field(default="", max_length=4000)
    evidence_ids: list[str] = Field(default_factory=list)
    # Kept as an input compatibility field for early Phase 0 analysis payloads.
    certainty: ClaimCertainty | None = None

    @property
    def effective_confidence(self) -> ClaimConfidence:
        if self.confidence != ClaimConfidence.UNKNOWN:
            return self.confidence
        return {
            ClaimCertainty.CONFIRMED: ClaimConfidence.CONFIRMED,
            ClaimCertainty.STRONGLY_SUPPORTED: ClaimConfidence.HIGH,
            ClaimCertainty.POTENTIAL: ClaimConfidence.MEDIUM,
            ClaimCertainty.UNKNOWN: ClaimConfidence.UNKNOWN,
            None: ClaimConfidence.UNKNOWN,
        }[self.certainty]


class AnalysisResponse(BaseModel):
    """Structured output; assertive claims need explicit evidence references."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(max_length=4000)
    claims: list[AnalysisClaim] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_evidence_links(self) -> "AnalysisResponse":
        claim_ids = [claim.claim_id for claim in self.claims]
        if len(claim_ids) != len(set(claim_ids)):
            raise ValueError("Claim IDs must be unique within one analysis.")
        known_ids = {item.id for item in self.evidence}
        if len(known_ids) != len(self.evidence):
            raise ValueError("Evidence IDs must be unique within one analysis.")
        for claim in self.claims:
            missing = set(claim.evidence_ids) - known_ids
            if missing:
                raise ValueError(
                    f"Claim references unknown evidence IDs: {', '.join(sorted(missing))}"
                )
            if claim.effective_confidence in {ClaimConfidence.CONFIRMED, ClaimConfidence.HIGH}:
                if not claim.evidence_ids:
                    raise ValueError(
                        f"{claim.effective_confidence.value} claims require evidence references."
                    )
            if claim.verification_status == VerificationStatus.VERIFIED and not claim.evidence_ids:
                raise ValueError("Verified claims require evidence references.")
            cited = [item for item in self.evidence if item.id in claim.evidence_ids]
            dependency_kinds = {"dependency_update", "build_configuration", "artifact_metadata"}
            if (
                ChangeClassification.NEW_FEATURE in claim.classifications
                and cited
                and all(item.kind in dependency_kinds for item in cited)
                and claim.effective_confidence in {ClaimConfidence.CONFIRMED, ClaimConfidence.HIGH}
            ):
                raise ValueError(
                    "Dependency or build evidence alone cannot confirm a user-facing new feature."
                )
        return self


def provider_json_schema() -> dict[str, object]:
    """Return a strict, fully-required schema accepted by structured-output APIs."""
    claim: dict[str, object] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "claim_id": {"type": "string"},
            "statement": {"type": "string"},
            "classifications": {
                "type": "array",
                "items": {"type": "string", "enum": [item.value for item in ChangeClassification]},
            },
            "confidence": {"type": "string", "enum": [item.value for item in ClaimConfidence]},
            "verification_status": {
                "type": "string",
                "enum": [item.value for item in VerificationStatus],
            },
            "explanation": {"type": "string"},
            "evidence_ids": {"type": "array", "items": {"type": "string"}},
        },
        "required": [
            "claim_id",
            "statement",
            "classifications",
            "confidence",
            "verification_status",
            "explanation",
            "evidence_ids",
        ],
    }
    evidence: dict[str, object] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "id": {"type": "string"},
            "description": {"type": "string"},
            "source_uri": {"type": ["string", "null"]},
            "sha256": {"type": ["string", "null"]},
            "excerpt": {"type": ["string", "null"]},
            "kind": {"type": "string"},
        },
        "required": ["id", "description", "source_uri", "sha256", "excerpt", "kind"],
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "summary": {"type": "string"},
            "claims": {"type": "array", "items": claim},
            "evidence": {"type": "array", "items": evidence},
        },
        "required": ["summary", "claims", "evidence"],
    }


def validate_analysis(payload: object) -> AnalysisResponse:
    """Validate a provider response and expose a domain-specific failure."""
    try:
        return AnalysisResponse.model_validate(payload)
    except ValidationError as exc:
        raise EvidenceValidationError(f"AI analysis failed evidence validation: {exc}") from exc
