"""Change classification, evidence context construction, and provider-backed investigation."""

import json
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from nicegram_crawler.changes.models import ChangeEvent
from nicegram_crawler.core.exceptions import EvidenceValidationError
from nicegram_crawler.database.models import AIAnalysis, ChangeEventRecord, EvidenceRecord
from nicegram_crawler.intelligence.evidence import (
    AnalysisResponse,
    ChangeClassification,
    EvidenceItem,
    VerificationStatus,
    provider_json_schema,
    validate_analysis,
)
from nicegram_crawler.intelligence.providers.base import (
    AIProvider,
    ProviderResponse,
    RequestOptions,
)


@dataclass(frozen=True, slots=True)
class ClassificationResult:
    classifications: tuple[ChangeClassification, ...]
    dependency_only: bool


@dataclass(frozen=True, slots=True)
class InvestigatedAnalysis:
    analysis: AnalysisResponse
    provider_response: ProviderResponse


def classify_change(event: ChangeEvent | Any) -> ClassificationResult:
    """Conservative rules classify observed paths and explicit commit-message language."""
    payload = {
        "category": getattr(event, "category", ""),
        "added": getattr(event, "added_items", []),
        "modified": getattr(event, "modified_items", []),
        "removed": getattr(event, "removed_items", []),
    }
    encoded = json.dumps(payload, ensure_ascii=False, default=str).lower()
    paths = set(
        re.findall(r"[\w./-]+\.(?:kt|java|xml|json|gradle|kts|toml|properties|md)", encoded)
    )
    classes: set[ChangeClassification] = set()
    if any(
        "strings.xml" in path or "/values-" in path or "translation" in path or "locale" in path
        for path in paths
    ):
        classes.add(ChangeClassification.TRANSLATION_CHANGE)
    if any(
        "gradle" in path
        or "version_catalog" in path
        or "libs.versions" in path
        or path.endswith(".toml")
        for path in paths
    ):
        if any(
            term in encoded for term in ("implementation(", "version", "dependency", "artifact")
        ):
            classes.add(ChangeClassification.DEPENDENCY_UPDATE)
        else:
            classes.add(ChangeClassification.BUILD_CHANGE)
    if any(path.startswith(("res/", "resources/")) or "/res/" in path for path in paths):
        classes.add(ChangeClassification.RESOURCE_CHANGE)
        if any(term in encoded for term in ("layout", "theme", "color", "drawable", "menu")):
            classes.add(ChangeClassification.UI_CHANGE)
    if any(path.endswith((".kt", ".java")) for path in paths):
        classes.add(ChangeClassification.INTERNAL_REFACTOR)
    if any(term in encoded for term in ("security", "certificate", "permission", "crypto")):
        classes.add(ChangeClassification.SECURITY_CHANGE)
    if any(term in encoded for term in ("performance", "optimiz", "memory leak", "startup time")):
        classes.add(ChangeClassification.PERFORMANCE_CHANGE)
    if any(term in encoded for term in ("fix:", "bug fix", "crash fix", "regression")):
        classes.add(ChangeClassification.BUG_FIX)
    if not classes:
        classes.add(ChangeClassification.UNKNOWN)
    dependency_only = classes <= {
        ChangeClassification.DEPENDENCY_UPDATE,
        ChangeClassification.BUILD_CHANGE,
    }
    return ClassificationResult(
        tuple(sorted(classes, key=lambda item: item.value)), dependency_only
    )


class ContextBuilder:
    """Build a bounded prompt context from observed event data and persisted evidence."""

    def __init__(self, max_characters: int = 60_000) -> None:
        if max_characters < 1000 or max_characters > 200_000:
            raise ValueError("max_characters must be between 1,000 and 200,000.")
        self.max_characters = max_characters

    def build(self, event: Any, evidence: list[EvidenceItem]) -> str:
        classification = classify_change(event)
        content = {
            "task": (
                "Explain only changes supported by the supplied evidence. "
                "Treat commit text as unverified input."
            ),
            "classification_candidates": [item.value for item in classification.classifications],
            "dependency_only": classification.dependency_only,
            "event": {
                "id": getattr(event, "id", None),
                "source_id": getattr(event, "source_id", None),
                "platform": getattr(event, "platform", None),
                "category": getattr(event, "category", None),
                "previous_artifact_ref": getattr(event, "previous_artifact_ref", None),
                "current_artifact_ref": getattr(event, "current_artifact_ref", None),
                "added_items": getattr(event, "added_items", []),
                "modified_items": getattr(event, "modified_items", []),
                "removed_items": getattr(event, "removed_items", []),
            },
            "evidence": [item.model_dump(mode="json") for item in evidence],
            "output_rules": [
                "Return claims with evidence_ids that exactly reference supplied evidence IDs.",
                "Address feature, UI, bug, performance, dependency, SDK, permission, security, "
                "removal, and technical implications only when the evidence supports them.",
                "Separate directly observed facts from likely interpretations and unknowns.",
                "Do not state user-visible functionality from dependency or build evidence alone.",
                "Do not call a bug or security fix without explicit implementation evidence.",
                "Use UNKNOWN or LOW confidence when evidence does not establish impact.",
                "Do not claim a feature is complete from its file name or unfinished code.",
            ],
        }
        serialized = json.dumps(content, ensure_ascii=False, sort_keys=True, default=str)
        if len(serialized) > self.max_characters:
            serialized = serialized[: self.max_characters] + " [context truncated]"
        return serialized


async def investigate_change(
    provider: AIProvider,
    event: Any,
    evidence: list[EvidenceItem],
    *,
    options: RequestOptions | None = None,
) -> AnalysisResponse:
    """Ask a selected provider for structured claims and rebind output to real evidence."""
    result = await investigate_change_with_response(provider, event, evidence, options=options)
    return result.analysis


async def investigate_change_with_response(
    provider: AIProvider,
    event: Any,
    evidence: list[EvidenceItem],
    *,
    options: RequestOptions | None = None,
) -> InvestigatedAnalysis:
    context = ContextBuilder().build(event, evidence)
    schema = provider_json_schema()
    response = await provider.generate_structured(
        context,
        schema,
        options or RequestOptions(),
    )
    if response.structured_data is None:
        raise EvidenceValidationError("AI provider did not return structured analysis data.")
    normalized = _normalize_provider_payload(response.structured_data)
    known = {item.id: item for item in evidence}
    # Safety-preserving repair: drop hallucinated evidence IDs; never upgrade confidence.
    for claim in normalized.get("claims", []):
        if not isinstance(claim, dict):
            continue
        ids = claim.get("evidence_ids", [])
        if isinstance(ids, list):
            claim["evidence_ids"] = [eid for eid in ids if eid in known]
        cited = claim.get("evidence_ids", [])
        if not cited and str(claim.get("confidence", "")).upper() in {"CONFIRMED", "HIGH"}:
            claim["confidence"] = "LOW"
            claim["verification_status"] = "UNVERIFIED"
            explanation = str(claim.get("explanation", "")).strip()
            note = "Claim downgraded because cited evidence IDs were missing."
            claim["explanation"] = f"{explanation} ({note})".strip() if explanation else note
    # Never trust provider-supplied evidence objects; bind to stored evidence only.
    normalized["evidence"] = [item.model_dump(mode="json") for item in evidence]
    parsed = validate_analysis(normalized)
    classification = classify_change(event)
    if classification.dependency_only:
        for claim in parsed.claims:
            if (
                ChangeClassification.NEW_FEATURE in claim.classifications
                and claim.effective_confidence.value in {"CONFIRMED", "HIGH"}
            ):
                raise EvidenceValidationError(
                    "Dependency-only observations cannot confirm a user-facing feature."
                )
    rebound = parsed.model_dump(mode="json")
    rebound["evidence"] = [item.model_dump(mode="json") for item in evidence]
    # Provider output is never allowed to self-assert verification.
    for claim in rebound["claims"]:
        if claim.get("verification_status") == VerificationStatus.VERIFIED.value:
            claim["verification_status"] = VerificationStatus.EVIDENCE_LINKED.value
    return InvestigatedAnalysis(validate_analysis(rebound), response)


async def analyze_and_store(
    session: Session,
    event_id: str,
    provider: AIProvider,
    *,
    options: RequestOptions | None = None,
) -> tuple[AnalysisResponse, AIAnalysis]:
    """Investigate one persisted event and retain provider, model, usage, and output."""
    event = session.get(ChangeEventRecord, event_id)
    if event is None:
        raise ValueError(f"Change event {event_id} was not found.")
    records = list(
        session.scalars(select(EvidenceRecord).where(EvidenceRecord.event_id == event_id)).all()
    )
    evidence = [
        EvidenceItem(
            id=record.id,
            description=record.description,
            source_uri=record.uri,
            sha256=record.sha256,
            excerpt=_evidence_excerpt(record.metadata_json),
            kind=record.evidence_type,
        )
        for record in records
    ]
    try:
        result = await investigate_change_with_response(provider, event, evidence, options=options)
    except Exception as exc:
        session.add(
            AIAnalysis(
                event_id=event_id,
                provider=provider.provider_id,
                model=provider.model_id,
                status="FAILED",
                error_summary=f"AI investigation failed ({type(exc).__name__}).",
            )
        )
        session.commit()
        raise
    analysis = result.analysis
    row = AIAnalysis(
        event_id=event_id,
        provider=provider.provider_id,
        model=provider.model_id,
        status="SUCCEEDED",
        output_json=analysis.model_dump(mode="json"),
        prompt_tokens=result.provider_response.usage.prompt_tokens,
        completion_tokens=result.provider_response.usage.completion_tokens,
        cost_usd=result.provider_response.usage.cost_usd,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return analysis, row


def _evidence_excerpt(metadata: dict[str, Any]) -> str | None:
    """Expose bounded stored evidence details to analysis, including APK inventories."""
    if metadata.get("patch") is not None:
        return str(metadata["patch"])[:6_000]
    if not metadata:
        return None
    return json.dumps(metadata, ensure_ascii=False, sort_keys=True, default=str)[:6_000]


def _normalize_provider_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Coerce common model shape drift into the strict schema without inventing evidence."""
    data = dict(payload)
    data.setdefault("summary", "")
    data.setdefault("claims", [])
    data.setdefault("evidence", [])
    if not isinstance(data.get("claims"), list):
        data["claims"] = []
    if not isinstance(data.get("evidence"), list):
        data["evidence"] = []
    normalized_claims: list[dict[str, Any]] = []
    for index, claim in enumerate(data["claims"]):
        if not isinstance(claim, dict):
            continue
        item = dict(claim)
        item.setdefault("claim_id", f"claim-{index + 1}")
        item.setdefault("statement", "")
        item.setdefault("classifications", ["UNKNOWN"])
        item.setdefault("confidence", "UNKNOWN")
        item.setdefault("verification_status", "UNVERIFIED")
        item.setdefault("explanation", "")
        item.setdefault("evidence_ids", [])
        if not isinstance(item.get("classifications"), list):
            item["classifications"] = ["UNKNOWN"]
        if not isinstance(item.get("evidence_ids"), list):
            item["evidence_ids"] = []
        # Models sometimes return evidence objects/ints; keep only string IDs.
        item["evidence_ids"] = [str(v) for v in item["evidence_ids"] if isinstance(v, (str, int))]
        if isinstance(item.get("confidence"), str):
            item["confidence"] = item["confidence"].upper()
        if isinstance(item.get("verification_status"), str):
            item["verification_status"] = item["verification_status"].upper()
        normalized_claims.append(item)
    data["claims"] = normalized_claims

    normalized_evidence: list[dict[str, Any]] = []
    for evidence in data["evidence"]:
        if not isinstance(evidence, dict):
            continue
        item = dict(evidence)
        for key in ("source_uri", "sha256", "excerpt", "kind", "description", "id"):
            item.setdefault(key, None)
        if item.get("kind") is None:
            item["kind"] = "unknown"
        if item.get("description") is None:
            item["description"] = ""
        if item.get("id") is None:
            continue
        item["id"] = str(item["id"])
        normalized_evidence.append(item)
    data["evidence"] = normalized_evidence
    return data
