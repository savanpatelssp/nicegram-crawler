"""Evidence-first historical intelligence services for stored Android and iOS data."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nicegram_crawler.core.exceptions import CrawlerError
from nicegram_crawler.database.models import (
    ChangeEventRecord,
    EvidenceRecord,
    FeatureObservation,
    IntelligenceQuery,
    ParitySnapshot,
    Release,
    ReleaseDNAProfile,
    SecurityFinding,
)

LIFECYCLE_STATES = frozenset(
    {
        "DISCOVERED",
        "INTRODUCED",
        "ACTIVE",
        "MODIFIED",
        "EXPANDED",
        "DEPRECATED",
        "REMOVED",
        "POSSIBLY_REMOVED",
        "UNKNOWN",
    }
)
CONFIDENCE_LEVELS = frozenset({"CONFIRMED", "LIKELY", "POSSIBLE", "UNKNOWN"})
SECURITY_SEVERITIES = frozenset(
    {"UNRATED", "INFORMATIONAL", "LOW", "MEDIUM", "HIGH", "CRITICAL"}
)
SECURITY_STATUSES = frozenset(
    {
        "CONFIRMED_VULNERABILITY",
        "POTENTIAL_CONCERN",
        "CONFIGURATION_CHANGE",
        "ADVISORY",
        "UNVERIFIED",
    }
)
PRESENT_STATES = frozenset({"DISCOVERED", "INTRODUCED", "ACTIVE", "MODIFIED", "EXPANDED"})
_FEATURE_NOTE_PATTERNS = (
    re.compile(r"^\s*(?:[-*•]\s*)?(?:new(?:\s+feature)?\s*[:—-]\s*)(?P<name>.+)$", re.I),
    re.compile(r"^\s*(?:[-*•]\s*)?(?:added|introduces?|introduced)\s+(?P<name>.+)$", re.I),
)
_GENERIC_FEATURE_NOTES = frozenset(
    {
        "app stability improvements",
        "stability improvements",
        "bug fixes",
        "various improvements",
        "performance improvements",
        "minor improvements",
        "enhancements and bug fixes",
    }
)
_SOURCE_FEATURES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        "TON Connect wallet integration",
        ("ton_connect", "gram-wallet", "gramwalletadapter"),
        "The official comparison adds source paths for a Gram wallet and TON Connect integration.",
    ),
    (
        "Prisma syntax highlighting",
        ("prismaengine", "syntaxhighlighter", "grammars.dat"),
        "The official release comparison adds Prisma grammar or syntax-highlighting source files.",
    ),
    (
        "Audio noise suppression support",
        ("rnnoise", "noisesuppressor"),
        "The official release comparison adds RNNoise-based audio processing source references.",
    ),
)
ALLOWED_FEATURE_TRANSITIONS: dict[str, frozenset[str]] = {
    "DISCOVERED": frozenset({"DISCOVERED", "INTRODUCED", "ACTIVE", "UNKNOWN"}),
    "INTRODUCED": frozenset(
        {
            "INTRODUCED",
            "ACTIVE",
            "MODIFIED",
            "EXPANDED",
            "DEPRECATED",
            "POSSIBLY_REMOVED",
            "REMOVED",
            "UNKNOWN",
        }
    ),
    "ACTIVE": frozenset(
        {"ACTIVE", "MODIFIED", "EXPANDED", "DEPRECATED", "POSSIBLY_REMOVED", "REMOVED", "UNKNOWN"}
    ),
    "MODIFIED": frozenset(
        {"ACTIVE", "MODIFIED", "EXPANDED", "DEPRECATED", "POSSIBLY_REMOVED", "REMOVED", "UNKNOWN"}
    ),
    "EXPANDED": frozenset(
        {"ACTIVE", "MODIFIED", "EXPANDED", "DEPRECATED", "POSSIBLY_REMOVED", "REMOVED", "UNKNOWN"}
    ),
    "DEPRECATED": frozenset(
        {"ACTIVE", "DEPRECATED", "POSSIBLY_REMOVED", "REMOVED", "UNKNOWN"}
    ),
    "POSSIBLY_REMOVED": frozenset(
        {"ACTIVE", "MODIFIED", "EXPANDED", "DEPRECATED", "POSSIBLY_REMOVED", "REMOVED", "UNKNOWN"}
    ),
    "REMOVED": frozenset({"INTRODUCED", "DISCOVERED", "REMOVED", "UNKNOWN"}),
    "UNKNOWN": LIFECYCLE_STATES,
}


def generate_release_dna(
    session: Session, *, platform: str, version: str
) -> tuple[ReleaseDNAProfile, bool]:
    """Persist a source-attributed release profile without filling missing evidence."""
    release = _get_release(session, platform, version)
    metadata = release.metadata_json if isinstance(release.metadata_json, dict) else {}
    release_url = release.source_url
    artifact_url = release.artifact_url
    evidence_refs = [ref for ref in (release_url, artifact_url) if isinstance(ref, str) and ref]
    release_event_id = str(uuid5(NAMESPACE_URL, f"nicegram-crawler:release:{release.id}"))
    artifact_evidence = list(
        session.scalars(
            select(EvidenceRecord).where(
                EvidenceRecord.event_id == release_event_id,
                EvidenceRecord.evidence_type.in_(("apk_inspection", "apk_comparison")),
            )
        ).all()
    )
    inventories = [
        {
            "evidence_id": record.id,
            "evidence_type": record.evidence_type,
            "sha256": record.sha256,
            **record.metadata_json,
        }
        for record in artifact_evidence
    ]
    evidence_refs.extend(f"evidence:{record.id}" for record in artifact_evidence)
    artifact_status = "METADATA_AVAILABLE" if artifact_url else "UNAVAILABLE"
    release_at = _as_utc(release.released_at or release.created_at)
    previous = session.scalar(
        select(Release)
        .where(
            Release.platform == release.platform,
            func.coalesce(Release.released_at, Release.created_at) < release_at,
        )
        .order_by(func.coalesce(Release.released_at, Release.created_at).desc())
        .limit(1)
    )
    following = session.scalar(
        select(Release)
        .where(
            Release.platform == release.platform,
            func.coalesce(Release.released_at, Release.created_at) > release_at,
        )
        .order_by(func.coalesce(Release.released_at, Release.created_at))
        .limit(1)
    )
    previous_at = (
        _as_utc(previous.released_at or previous.created_at) if previous else None
    )
    interval_days = (release_at - previous_at).total_seconds() / 86_400 if previous_at else None
    profile_json: dict[str, Any] = {
        "platform": release.platform,
        "version": release.version,
        "build_number": metadata.get("build_number") or release.version_code,
        "released_at": release.released_at.isoformat() if release.released_at else None,
        "source_url": release_url,
        "artifact": {
            "status": artifact_status,
            "url": artifact_url,
            "sha256": release.artifact_sha256,
            "size_bytes": release.artifact_size,
        },
        "technical_metadata": metadata,
        "historical_context": {
            "previous_release": previous.version if previous else None,
            "next_release": following.version if following else None,
            "interval_from_previous_days": interval_days,
        },
        "artifact_analysis": inventories,
        "inventory_status": "STATIC_INVENTORY_AVAILABLE" if inventories else "NOT_AVAILABLE",
        "limitations": (
            [
                "APK inventory is static evidence and does not establish runtime behavior or "
                "fully analyze DEX code."
            ]
            if inventories
            else [
                "No artifact-derived components, permissions, dependencies, or resources are "
                "stored for this release."
            ]
        ),
    }
    serialized = json.dumps(profile_json, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    profile_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    existing = session.scalar(
        select(ReleaseDNAProfile).where(
            ReleaseDNAProfile.release_id == release.id,
            ReleaseDNAProfile.profile_hash == profile_hash,
        )
    )
    if existing is not None:
        return existing, False
    row = ReleaseDNAProfile(
        release_id=release.id,
        profile_hash=profile_hash,
        profile_json=profile_json,
        evidence_refs=evidence_refs,
        confidence="CONFIRMED" if release_url else "UNKNOWN",
    )
    session.add(row)
    session.flush()
    return row, True


def compare_release_dna(
    session: Session, *, platform: str, version_a: str, version_b: str
) -> dict[str, Any]:
    """Compare two previously generated profiles field by field."""
    first_release = _get_release(session, platform, version_a)
    second_release = _get_release(session, platform, version_b)
    first = _latest_dna(session, first_release.id)
    second = _latest_dna(session, second_release.id)
    if first is None or second is None:
        raise CrawlerError("Generate Release DNA profiles for both releases before comparing them.")
    left = _flatten(first.profile_json)
    right = _flatten(second.profile_json)
    added = [{"field": key, "value": right[key]} for key in sorted(right.keys() - left.keys())]
    removed = [{"field": key, "value": left[key]} for key in sorted(left.keys() - right.keys())]
    modified = [
        {"field": key, "before": left[key], "after": right[key]}
        for key in sorted(left.keys() & right.keys())
        if left[key] != right[key]
    ]
    return {
        "platform": platform,
        "version_a": version_a,
        "version_b": version_b,
        "added": added,
        "removed": removed,
        "modified": modified,
        "limitations": [
            "Comparison covers stored release metadata only; artifact inventories are unavailable."
        ],
    }


def record_feature_observation(
    session: Session,
    *,
    feature_name: str,
    platform: str,
    version: str,
    lifecycle_state: str,
    evidence_refs: Iterable[str],
    confidence: str = "POSSIBLE",
    detection_method: str = "HUMAN_REVIEW",
    description: str = "",
) -> tuple[FeatureObservation, bool]:
    """Append one immutable feature observation; repeated identical submissions are idempotent."""
    name = feature_name.strip()
    normalized_platform = platform.strip().lower()
    state = lifecycle_state.strip().upper()
    certainty = confidence.strip().upper()
    method = detection_method.strip().upper()
    if not name or len(name) > 300:
        raise CrawlerError("Feature name must contain 1 to 300 characters.")
    if normalized_platform not in {"android", "ios"}:
        raise CrawlerError("Feature platform must be android or ios.")
    if state not in LIFECYCLE_STATES:
        raise CrawlerError("Unsupported feature lifecycle state.")
    if certainty not in CONFIDENCE_LEVELS:
        raise CrawlerError("Unsupported evidence confidence level.")
    if method not in {"SOURCE_CODE", "RELEASE_NOTES", "ARTIFACT", "AI_ASSISTED", "HUMAN_REVIEW"}:
        raise CrawlerError("Unsupported feature detection method.")
    release = _get_release(session, normalized_platform, version)
    refs = _validated_evidence_refs(session, evidence_refs)
    key = _feature_key(name)
    if not key:
        raise CrawlerError("Feature name must contain at least one letter or number.")
    existing = session.scalar(
        select(FeatureObservation).where(
            FeatureObservation.feature_key == key,
            FeatureObservation.release_id == release.id,
        )
    )
    if existing is not None:
        if (
            existing.lifecycle_state == state
            and existing.feature_name == name
            and existing.evidence_refs == refs
            and existing.confidence == certainty
            and existing.detection_method == method
            and existing.description == description.strip()
        ):
            return existing, False
        raise CrawlerError(
            "A different feature observation already exists for this release; historical "
            "observations are immutable."
        )
    prior = _previous_feature_observation(session, release, key, normalized_platform)
    if state in {"REMOVED", "POSSIBLY_REMOVED"} and (
        prior is None or prior.lifecycle_state not in PRESENT_STATES | {"DEPRECATED"}
    ):
        raise CrawlerError(
            "Removal requires a previously observed feature; absence from release notes "
            "is not evidence."
        )
    if state == "REMOVED" and certainty != "CONFIRMED":
        raise CrawlerError(
            "REMOVED requires confirmed evidence; use POSSIBLY_REMOVED when uncertain."
        )
    if prior is not None and state not in ALLOWED_FEATURE_TRANSITIONS[prior.lifecycle_state]:
        raise CrawlerError(
            f"Feature lifecycle transition {prior.lifecycle_state} -> {state} is not allowed."
        )
    row = FeatureObservation(
        feature_key=key,
        feature_name=name,
        platform=normalized_platform,
        release_id=release.id,
        lifecycle_state=state,
        confidence=certainty,
        detection_method=method,
        description=description.strip(),
        evidence_refs=refs,
    )
    session.add(row)
    session.flush()
    return row, True


def discover_features_from_release(session: Session, release: Release) -> list[FeatureObservation]:
    """Record explicit note/source candidates as low-confidence discoveries."""
    metadata = release.metadata_json if isinstance(release.metadata_json, dict) else {}
    source_releases = metadata.get("source_releases", {})
    notes: list[tuple[str, str]] = []
    if isinstance(metadata.get("release_notes"), str):
        notes.append((metadata["release_notes"], str(release.source_url or "")))
    if isinstance(source_releases, dict):
        for source in source_releases.values():
            if isinstance(source, dict) and isinstance(source.get("release_notes"), str):
                source_url = source.get("source_url")
                notes.append((source["release_notes"], str(source_url or release.source_url or "")))

    discovered: list[FeatureObservation] = []
    for note_text, source_url in notes:
        if not source_url.startswith("https://"):
            continue
        for line in note_text.splitlines():
            candidate = line.strip()
            if len(candidate) < 4 or len(candidate) > 300:
                continue
            if candidate.casefold().rstrip(".! ") in _GENERIC_FEATURE_NOTES:
                continue
            match = next(
                (
                    match
                    for pattern in _FEATURE_NOTE_PATTERNS
                    if (match := pattern.match(candidate)) is not None
                ),
                None,
            )
            if match is None:
                continue
            name = match.group("name").strip().rstrip(".! ")
            if len(name) < 4 or name.casefold() in _GENERIC_FEATURE_NOTES:
                continue
            observation = _record_feature_candidate(
                session,
                release,
                feature_name=name,
                evidence_url=source_url,
                detection_method="RELEASE_NOTES",
                description=f"Explicit release-note candidate: {candidate}",
            )
            if observation is not None:
                discovered.append(observation)

    if isinstance(source_releases, dict):
        for source in source_releases.values():
            comparison = source.get("comparison") if isinstance(source, dict) else None
            if not isinstance(comparison, dict) or comparison.get("available") is not True:
                continue
            compare_url = comparison.get("compare_url")
            files = comparison.get("files", [])
            if not isinstance(compare_url, str) or not compare_url.startswith("https://"):
                continue
            if not isinstance(files, list):
                continue
            paths_and_patches = [
                f"{item.get('filename', '')} {item.get('patch', '')}".casefold()
                for item in files
                if isinstance(item, dict)
            ]
            for feature_name, signatures, description in _SOURCE_FEATURES:
                if any(
                    signature in path_and_patch
                    for signature in signatures
                    for path_and_patch in paths_and_patches
                ):
                    observation = _record_feature_candidate(
                        session,
                        release,
                        feature_name=feature_name,
                        evidence_url=compare_url,
                        detection_method="SOURCE_CODE",
                        description=description,
                    )
                    if observation is not None:
                        discovered.append(observation)
    if discovered:
        compare_feature_parity(session)
    return discovered


def _record_feature_candidate(
    session: Session,
    release: Release,
    *,
    feature_name: str,
    evidence_url: str,
    detection_method: str,
    description: str,
) -> FeatureObservation | None:
    key = _feature_key(feature_name)
    prior = _previous_feature_observation(session, release, key, release.platform)
    state = "DISCOVERED" if prior is None or prior.lifecycle_state == "REMOVED" else "ACTIVE"
    try:
        observation, created = record_feature_observation(
            session,
            feature_name=feature_name,
            platform=release.platform,
            version=release.version,
            lifecycle_state=state,
            evidence_refs=[evidence_url],
            confidence="POSSIBLE",
            detection_method=detection_method,
            description=description,
        )
    except CrawlerError:
        # Conflicting prior evidence stays in history for review; it never aborts collection.
        return None
    return observation if created else None


def feature_history(session: Session, feature_name_or_key: str) -> list[FeatureObservation]:
    key = _feature_key(feature_name_or_key)
    return list(
        session.scalars(
            select(FeatureObservation)
            .where(FeatureObservation.feature_key == key)
            .order_by(FeatureObservation.observed_at, FeatureObservation.id)
        ).all()
    )


def record_security_finding(
    session: Session,
    *,
    platform: str,
    category: str,
    severity: str,
    status: str,
    confidence: str,
    explanation: str,
    recommendation: str,
    evidence_refs: Iterable[str],
    version: str | None = None,
    affected_component: str | None = None,
    advisory_id: str | None = None,
    advisory_url: str | None = None,
) -> tuple[SecurityFinding, bool]:
    normalized_platform = platform.strip().lower()
    normalized_severity = severity.strip().upper()
    normalized_status = status.strip().upper()
    normalized_confidence = confidence.strip().upper()
    if normalized_platform not in {"android", "ios"}:
        raise CrawlerError("Security finding platform must be android or ios.")
    if normalized_severity not in SECURITY_SEVERITIES:
        raise CrawlerError("Unsupported security severity.")
    if normalized_status not in SECURITY_STATUSES:
        raise CrawlerError("Unsupported security finding status.")
    if normalized_confidence not in CONFIDENCE_LEVELS:
        raise CrawlerError("Unsupported evidence confidence level.")
    if not category.strip() or not explanation.strip() or not recommendation.strip():
        raise CrawlerError(
            "Security finding category, explanation, and recommendation are required."
        )
    release = _get_release(session, normalized_platform, version) if version else None
    refs = _validated_evidence_refs(session, evidence_refs)
    if advisory_url and urlparse(advisory_url).scheme != "https":
        raise CrawlerError("Security advisory URLs must use HTTPS.")
    identity = {
        "platform": normalized_platform,
        "release_id": release.id if release else None,
        "category": category.strip(),
        "component": affected_component,
        "advisory_id": advisory_id,
        "advisory_url": advisory_url,
        "evidence_refs": refs,
        "severity": normalized_severity,
        "status": normalized_status,
        "confidence": normalized_confidence,
        "explanation": explanation.strip(),
        "recommendation": recommendation.strip(),
    }
    fingerprint = hashlib.sha256(
        json.dumps(identity, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    existing = session.scalar(
        select(SecurityFinding).where(SecurityFinding.fingerprint == fingerprint)
    )
    if existing is not None:
        return existing, False
    row = SecurityFinding(
        fingerprint=fingerprint,
        release_id=release.id if release else None,
        platform=normalized_platform,
        category=category.strip(),
        severity=normalized_severity,
        status=normalized_status,
        affected_component=affected_component.strip() if affected_component else None,
        advisory_id=advisory_id.strip() if advisory_id else None,
        advisory_url=advisory_url,
        confidence=normalized_confidence,
        explanation=explanation.strip(),
        recommendation=recommendation.strip(),
        evidence_refs=refs,
    )
    session.add(row)
    session.flush()
    return row, True


def list_security_findings(
    session: Session, *, severity: str | None = None, advisories_only: bool = False
) -> list[SecurityFinding]:
    query = select(SecurityFinding)
    if severity:
        query = query.where(SecurityFinding.severity == severity.strip().upper())
    if advisories_only:
        query = query.where(SecurityFinding.advisory_id.is_not(None))
    return list(
        session.scalars(query.order_by(SecurityFinding.created_at.desc()).limit(500)).all()
    )


def compare_feature_parity(session: Session) -> list[ParitySnapshot]:
    """Persist current comparisons; missing observations stay UNKNOWN, never absent."""
    observations = list(
        session.scalars(
            select(FeatureObservation)
            .join(Release, Release.id == FeatureObservation.release_id)
            .order_by(
                func.coalesce(Release.released_at, Release.created_at).desc(),
                FeatureObservation.observed_at.desc(),
            )
        ).all()
    )
    latest: dict[tuple[str, str], FeatureObservation] = {}
    for observation in observations:
        latest.setdefault((observation.feature_key, observation.platform), observation)
    feature_keys = sorted({key for key, _ in latest})
    created: list[ParitySnapshot] = []
    for key in feature_keys:
        android = latest.get((key, "android"))
        ios = latest.get((key, "ios"))
        android_state = android.lifecycle_state if android else "UNKNOWN"
        ios_state = ios.lifecycle_state if ios else "UNKNOWN"
        classification = _parity_classification(android_state, ios_state)
        refs = sorted(
            {
                ref
                for observation in (android, ios)
                if observation is not None
                for ref in observation.evidence_refs
            }
        )
        confidence = "UNKNOWN"
        if android and ios and classification != "UNKNOWN":
            confidence = (
                "CONFIRMED"
                if android.confidence == "CONFIRMED" and ios.confidence == "CONFIRMED"
                else "POSSIBLE"
            )
        payload = {
            "feature_key": key,
            "classification": classification,
            "android_observation_id": android.id if android else None,
            "ios_observation_id": ios.id if ios else None,
            "android_state": android_state,
            "ios_state": ios_state,
            "evidence_refs": refs,
        }
        snapshot_hash = hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        existing = session.scalar(
            select(ParitySnapshot).where(ParitySnapshot.snapshot_hash == snapshot_hash)
        )
        if existing is not None:
            continue
        row = ParitySnapshot(
            snapshot_hash=snapshot_hash,
            feature_key=key,
            classification=classification,
            android_observation_id=android.id if android else None,
            ios_observation_id=ios.id if ios else None,
            android_state=android_state,
            ios_state=ios_state,
            confidence=confidence,
            evidence_refs=refs,
        )
        session.add(row)
        session.flush()
        created.append(row)
    return created


def search_intelligence(session: Session, question: str, *, limit: int = 50) -> IntelligenceQuery:
    """Search stored release, event, and evidence records without generating unsupported facts."""
    normalized = " ".join(question.split())
    if not normalized or len(normalized) > 1_000:
        raise CrawlerError("Search question must contain 1 to 1000 characters.")
    if not 1 <= limit <= 200:
        raise CrawlerError("Search limit must be between 1 and 200.")
    terms = _search_terms(normalized)
    matches: list[dict[str, Any]] = []

    releases = session.scalars(
        select(Release).order_by(Release.created_at.desc()).limit(5_000)
    ).all()
    for release in releases:
        haystack = _search_blob(
            release.version,
            release.platform,
            release.source_url,
            release.artifact_url,
            release.metadata_json,
        )
        if _matches(haystack, terms):
            refs = [ref for ref in (release.source_url, release.artifact_url) if ref]
            matches.append(
                {
                    "record_type": "release",
                    "platform": release.platform,
                    "version": release.version,
                    "source_url": release.source_url,
                    "artifact_url": release.artifact_url,
                    "sha256": release.artifact_sha256,
                    "size_bytes": release.artifact_size,
                    "evidence_refs": refs,
                }
            )

    event_rows = session.scalars(
        select(ChangeEventRecord).order_by(ChangeEventRecord.detected_at.desc()).limit(5_000)
    ).all()
    for event in event_rows:
        haystack = _search_blob(
            event.platform,
            event.category,
            event.added_items,
            event.modified_items,
            event.removed_items,
        )
        if _matches(haystack, terms):
            refs = [item for item in event.evidence_refs if isinstance(item, str)]
            matches.append(
                {
                    "record_type": "change_event",
                    "platform": event.platform,
                    "category": event.category,
                    "detected_at": event.detected_at.isoformat(),
                    "event_id": event.id,
                    "evidence_refs": refs,
                }
            )

    evidence_rows = session.scalars(
        select(EvidenceRecord).order_by(EvidenceRecord.collected_at.desc()).limit(10_000)
    ).all()
    for evidence in evidence_rows:
        haystack = _search_blob(
            evidence.evidence_type,
            evidence.description,
            evidence.uri,
            evidence.metadata_json,
        )
        if _matches(haystack, terms):
            ref = f"evidence:{evidence.id}"
            refs = [ref, *([evidence.uri] if evidence.uri else [])]
            matches.append(
                {
                    "record_type": "evidence",
                    "evidence_id": evidence.id,
                    "evidence_type": evidence.evidence_type,
                    "description": evidence.description,
                    "source_url": evidence.uri,
                    "evidence_refs": refs,
                }
            )

    dna_rows = session.execute(
        select(ReleaseDNAProfile, Release)
        .join(Release, Release.id == ReleaseDNAProfile.release_id)
        .order_by(ReleaseDNAProfile.generated_at.desc())
        .limit(5_000)
    ).all()
    for profile, release in dna_rows:
        if _matches(_search_blob(profile.profile_json, release.platform, release.version), terms):
            matches.append(
                {
                    "record_type": "release_dna",
                    "platform": release.platform,
                    "version": release.version,
                    "profile_id": profile.id,
                    "profile": profile.profile_json,
                    "evidence_refs": profile.evidence_refs,
                }
            )

    feature_rows = session.execute(
        select(FeatureObservation, Release)
        .join(Release, Release.id == FeatureObservation.release_id)
        .order_by(FeatureObservation.observed_at.desc())
        .limit(5_000)
    ).all()
    for observation, release in feature_rows:
        if _matches(
            _search_blob(
                observation.feature_key,
                observation.feature_name,
                observation.lifecycle_state,
                observation.description,
                observation.platform,
                release.version,
            ),
            terms,
        ):
            matches.append(
                {
                    "record_type": "feature_observation",
                    "feature": observation.feature_name,
                    "platform": observation.platform,
                    "version": release.version,
                    "state": observation.lifecycle_state,
                    "confidence": observation.confidence,
                    "evidence_refs": observation.evidence_refs,
                }
            )

    security_rows = session.execute(
        select(SecurityFinding, Release)
        .outerjoin(Release, Release.id == SecurityFinding.release_id)
        .order_by(SecurityFinding.created_at.desc())
        .limit(5_000)
    ).all()
    for finding, release in security_rows:
        if _matches(
            _search_blob(
                finding.platform,
                finding.category,
                finding.severity,
                finding.status,
                finding.advisory_id,
                finding.affected_component,
                finding.explanation,
                finding.recommendation,
                release.version if release else None,
            ),
            terms,
        ):
            matches.append(
                {
                    "record_type": "security_finding",
                    "platform": finding.platform,
                    "version": release.version if release else None,
                    "severity": finding.severity,
                    "status": finding.status,
                    "category": finding.category,
                    "advisory_id": finding.advisory_id,
                    "evidence_refs": finding.evidence_refs,
                }
            )

    parity_rows = session.scalars(
        select(ParitySnapshot).order_by(ParitySnapshot.compared_at.desc()).limit(5_000)
    ).all()
    for parity in parity_rows:
        if _matches(
            _search_blob(
                parity.feature_key,
                parity.classification,
                parity.android_state,
                parity.ios_state,
            ),
            terms,
        ):
            matches.append(
                {
                    "record_type": "parity_snapshot",
                    "feature_key": parity.feature_key,
                    "classification": parity.classification,
                    "android_state": parity.android_state,
                    "ios_state": parity.ios_state,
                    "evidence_refs": parity.evidence_refs,
                }
            )

    matches = matches[:limit]
    evidence_refs = sorted(
        {ref for match in matches for ref in match["evidence_refs"] if isinstance(ref, str)}
    )
    sufficient = bool(matches)
    answer = (
        "Available stored evidence is insufficient to answer this question."
        if not sufficient
        else f"Found {len(matches)} matching stored record(s). "
        "Each result includes its stored evidence references."
    )
    result = IntelligenceQuery(
        question=normalized,
        answer=answer,
        answer_json={"mode": "DETERMINISTIC_DATABASE_SEARCH", "matches": matches},
        evidence_refs=evidence_refs,
        evidence_sufficient=sufficient,
    )
    session.add(result)
    session.flush()
    return result


def _get_release(session: Session, platform: str, version: str) -> Release:
    normalized_platform = platform.strip().lower()
    release = session.scalar(
        select(Release).where(
            Release.platform == normalized_platform,
            Release.version == version.strip(),
        )
    )
    if release is None:
        raise CrawlerError(f"Stored {normalized_platform} release {version!r} was not found.")
    return release


def _latest_dna(session: Session, release_id: str) -> ReleaseDNAProfile | None:
    return session.scalar(
        select(ReleaseDNAProfile)
        .where(ReleaseDNAProfile.release_id == release_id)
        .order_by(ReleaseDNAProfile.generated_at.desc())
        .limit(1)
    )


def _previous_feature_observation(
    session: Session, release: Release, feature_key: str, platform: str
) -> FeatureObservation | None:
    release_at = release.released_at or release.created_at
    return session.scalar(
        select(FeatureObservation)
        .join(Release, Release.id == FeatureObservation.release_id)
        .where(
            FeatureObservation.feature_key == feature_key,
            FeatureObservation.platform == platform,
            func.coalesce(Release.released_at, Release.created_at) < release_at,
        )
        .order_by(func.coalesce(Release.released_at, Release.created_at).desc())
        .limit(1)
    )


def _flatten(value: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    for key, item in value.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(item, dict):
            flattened.update(_flatten(item, path))
        else:
            flattened[path] = item
    return flattened


def _validated_evidence_refs(session: Session, references: Iterable[str]) -> list[str]:
    refs = sorted({value.strip() for value in references if value.strip()})
    if not refs:
        raise CrawlerError("At least one evidence reference is required.")
    for ref in refs:
        if ref.startswith("evidence:"):
            evidence_id = ref.removeprefix("evidence:")
            if session.get(EvidenceRecord, evidence_id) is None:
                raise CrawlerError("A referenced evidence record was not found.")
            continue
        parsed = urlparse(ref)
        if parsed.scheme != "https" or not parsed.netloc:
            raise CrawlerError("Evidence references must be stored evidence IDs or HTTPS URLs.")
    return refs


def _feature_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")[:160]


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _parity_classification(android_state: str, ios_state: str) -> str:
    if android_state in PRESENT_STATES and ios_state in PRESENT_STATES:
        return "FEATURE_PARITY" if android_state == ios_state else "PARTIAL_PARITY"
    if android_state in PRESENT_STATES and ios_state == "REMOVED":
        return "ANDROID_ONLY"
    if ios_state in PRESENT_STATES and android_state == "REMOVED":
        return "IOS_ONLY"
    if android_state == "UNKNOWN" and ios_state == "UNKNOWN":
        return "UNKNOWN"
    return "UNKNOWN"


def _search_terms(question: str) -> tuple[str, ...]:
    tokens = re.findall(r"[a-z0-9][a-z0-9._+-]*", question.casefold())
    stop_words = {
        "what",
        "when",
        "which",
        "were",
        "about",
        "from",
        "with",
        "show",
        "the",
        "and",
        "for",
        "are",
        "was",
        "changed",
        "in",
        "between",
    }
    useful = tuple(
        dict.fromkeys(token for token in tokens if token not in stop_words and len(token) > 1)
    )
    return useful or (question.casefold(),)


def _search_blob(*values: object) -> str:
    return json.dumps(values, ensure_ascii=False, default=str).casefold()


def _matches(haystack: str, terms: tuple[str, ...]) -> bool:
    return all(term in haystack for term in terms)
