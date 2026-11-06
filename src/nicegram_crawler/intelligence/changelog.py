"""Evidence-filtered release changelog generation and durable report storage."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from nicegram_crawler.database.models import ChangelogReport
from nicegram_crawler.intelligence.evidence import (
    AnalysisClaim,
    AnalysisResponse,
    ChangeClassification,
    ClaimConfidence,
    VerificationStatus,
)
from nicegram_crawler.intelligence.review import ReportWorkflowService

CATEGORY_LABELS: dict[ChangeClassification, tuple[str, str]] = {
    ChangeClassification.NEW_FEATURE: ("✨ NEW FEATURES", "✨ New Features"),
    ChangeClassification.FEATURE_IMPROVEMENT: ("⚡ IMPROVEMENTS", "⚡ Improvements"),
    ChangeClassification.BUG_FIX: ("🐛 BUG FIXES", "🐛 Bug Fixes"),
    ChangeClassification.FEATURE_REMOVAL: ("🗑 REMOVED FEATURES", "🗑 Removed Features"),
    ChangeClassification.SECURITY_CHANGE: ("🔐 SECURITY", "🔐 Security"),
    ChangeClassification.UI_CHANGE: ("🎨 UI/UX", "🎨 UI/UX"),
    ChangeClassification.PERFORMANCE_CHANGE: ("⚡ PERFORMANCE", "⚡ Performance"),
    ChangeClassification.DEPENDENCY_UPDATE: ("📦 DEPENDENCIES", "📦 Dependencies"),
    ChangeClassification.INTERNAL_REFACTOR: ("⚙️ TECHNICAL CHANGES", "⚙️ Technical Changes"),
    ChangeClassification.BUILD_CHANGE: ("⚙️ TECHNICAL CHANGES", "⚙️ Technical Changes"),
    ChangeClassification.TRANSLATION_CHANGE: ("🌍 TRANSLATIONS", "🌍 Translations"),
    ChangeClassification.RESOURCE_CHANGE: ("⚙️ TECHNICAL CHANGES", "⚙️ Technical Changes"),
    ChangeClassification.UNKNOWN: ("❓ UNKNOWN CHANGES", "❓ Unknown Changes"),
}


@dataclass(frozen=True, slots=True)
class ChangelogArtifacts:
    previous_version: str
    current_version: str
    user_friendly_markdown: str
    technical_markdown: str
    security_markdown: str
    developer_markdown: str
    report_json: dict[str, Any]
    limitations: tuple[str, ...]


def generate_changelog(
    previous_version: str,
    current_version: str,
    analysis: AnalysisResponse,
    *,
    platform: str = "android",
    previous_url: str | None = None,
    current_url: str | None = None,
    limitations: Sequence[str] = (),
) -> ChangelogArtifacts:
    """Render four release views; claims without evidence never appear as facts."""
    claims_by_key: dict[tuple[str, tuple[str, ...], tuple[str, ...]], AnalysisClaim] = {}
    for claim in analysis.claims:
        if not claim.evidence_ids:
            continue
        key = (
            claim.statement.strip(),
            tuple(sorted(item.value for item in claim.classifications)),
            tuple(sorted(claim.evidence_ids)),
        )
        claims_by_key.setdefault(key, claim)
    claims = list(claims_by_key.values())
    normalized_limitations = tuple(
        dict.fromkeys(item.strip() for item in limitations if item.strip())
    ) or ("Analysis is limited to supplied evidence and has not been independently verified.",)
    report_data: dict[str, Any] = {
        "platform": platform,
        "previous_version": previous_version,
        "current_version": current_version,
        "previous_url": previous_url,
        "current_url": current_url,
        "summary": (
            f"Evidence review produced {len(claims)} claim(s) linked to collected source records."
            if claims
            else "No evidence-backed claims are available yet."
        ),
        "claims": [claim.model_dump(mode="json") for claim in claims],
        "unpublished_claim_count": len(analysis.claims) - len(claims),
        "evidence": [item.model_dump(mode="json") for item in analysis.evidence],
        "limitations": list(normalized_limitations),
    }
    header = _header(previous_version, current_version, previous_url, current_url, platform)
    user_claims = [claim for claim in claims if not _technical_only(claim)]
    technical_claims = claims
    security_claims = [
        claim for claim in claims if ChangeClassification.SECURITY_CHANGE in claim.classifications
    ]
    grounded_summary = (
        f"Evidence review produced {len(claims)} claim(s) linked to collected source records."
        if claims
        else "No evidence-backed claims are available yet."
    )
    user_md = _render(
        header, grounded_summary, user_claims, technical=False, limitations=normalized_limitations
    )
    technical_md = _render(
        header,
        grounded_summary,
        technical_claims,
        technical=True,
        limitations=normalized_limitations,
    )
    security_md = _render_security(header, security_claims, normalized_limitations)
    developer_md = _render(
        header,
        grounded_summary,
        technical_claims,
        technical=True,
        developer=True,
        limitations=normalized_limitations,
    )
    report_data["reports"] = {
        "user_friendly_markdown": user_md,
        "technical_markdown": technical_md,
        "security_markdown": security_md,
        "developer_markdown": developer_md,
    }
    report_data["evidence_sufficient"] = bool(claims)
    return ChangelogArtifacts(
        previous_version,
        current_version,
        user_md,
        technical_md,
        security_md,
        developer_md,
        report_data,
        normalized_limitations,
    )


def persist_changelog(
    session: Session,
    release_id: str,
    previous_release_id: str | None,
    artifacts: ChangelogArtifacts,
) -> ChangelogReport:
    """Store the report as immutable historical output linked to a release range."""
    report = ChangelogReport(
        release_id=release_id,
        previous_release_id=previous_release_id,
        status=(
            "EVIDENCE_LINKED"
            if artifacts.report_json["evidence_sufficient"]
            else "INSUFFICIENT_EVIDENCE"
        ),
        workflow_status="DRAFT",
        markdown_content=artifacts.user_friendly_markdown,
        report_json=artifacts.report_json,
        evidence_count=len(artifacts.report_json.get("evidence", [])),
    )
    session.add(report)
    session.flush()
    ReportWorkflowService().generated(session, report)
    return report


def _header(
    previous: str,
    current: str,
    previous_url: str | None,
    current_url: str | None,
    platform: str,
) -> str:
    old = f"[{previous}]({previous_url})" if previous_url else previous
    new = f"[{current}]({current_url})" if current_url else current
    platform_label = "iOS" if platform.casefold() == "ios" else platform.capitalize()
    return f"# Nicegram {platform_label} {current}\n\nChanges from {old} to {new}."


def _render(
    header: str,
    summary: str,
    claims: list[AnalysisClaim],
    *,
    technical: bool,
    developer: bool = False,
    limitations: Sequence[str] = (),
) -> str:
    sections: dict[str, list[str]] = {}
    for claim in claims:
        if not claim.evidence_ids:
            continue
        for category in claim.classifications or [ChangeClassification.UNKNOWN]:
            label = CATEGORY_LABELS[category][0 if technical else 1]
            if not technical and category in {
                ChangeClassification.DEPENDENCY_UPDATE,
                ChangeClassification.INTERNAL_REFACTOR,
                ChangeClassification.BUILD_CHANGE,
                ChangeClassification.RESOURCE_CHANGE,
            }:
                continue
            line = f"- {claim.statement}"
            line += (
                f" *(confidence: {claim.confidence.value.lower()}; "
                f"verification: {claim.verification_status.value.lower()})*"
            )
            if developer and claim.explanation:
                line += f"\n  - Technical context: {claim.explanation}"
            line += f"\n  - Evidence: {', '.join(f'`{ref}`' for ref in claim.evidence_ids)}"
            sections.setdefault(label, []).append(line)
    result = [header, "", "## Summary", "", summary or "No concise summary was supplied."]
    for label, items in sections.items():
        result.extend(["", f"## {label}", "", *items])
    if not sections:
        result.extend(["", "No evidence-backed claims are available for this report."])
    result.extend(["", "## Investigation limitations", ""])
    result.extend(f"- {item}" for item in limitations)
    return "\n".join(result).strip() + "\n"


def _render_security(
    header: str, claims: list[AnalysisClaim], limitations: Sequence[str] = ()
) -> str:
    report = [header, "", "## Security-relevant observations", ""]
    if not claims:
        report.extend(
            [
                "No security-relevant changes were established by the collected evidence.",
                "",
                "## Confirmed vulnerability fixes",
                "",
                "No confirmed vulnerability fix is established by the supplied evidence.",
            ]
        )
        report.extend(["", "## Investigation limitations", ""])
        report.extend(f"- {item}" for item in limitations)
        return "\n".join(report) + "\n"
    confirmed_fixes = [
        claim
        for claim in claims
        if claim.confidence == ClaimConfidence.CONFIRMED
        and claim.verification_status == VerificationStatus.VERIFIED
        and any(
            word in claim.statement.lower()
            for word in ("vulnerability", "security fix", "security issue")
        )
    ]
    for claim in claims:
        report.append(
            f"- {claim.statement} (confidence: {claim.confidence.value.lower()}; "
            f"verification: {claim.verification_status.value.lower()})"
        )
        report.append(f"  - Evidence: {', '.join(f'`{ref}`' for ref in claim.evidence_ids)}")
    report.extend(["", "## Confirmed vulnerability fixes", ""])
    if confirmed_fixes:
        report.extend(f"- {claim.statement}" for claim in confirmed_fixes)
    else:
        report.append("No confirmed vulnerability fix is established by the supplied evidence.")
    report.extend(["", "## Investigation limitations", ""])
    report.extend(f"- {item}" for item in limitations)
    return "\n".join(report) + "\n"


def _technical_only(claim: AnalysisClaim) -> bool:
    technical = {
        ChangeClassification.DEPENDENCY_UPDATE,
        ChangeClassification.INTERNAL_REFACTOR,
        ChangeClassification.BUILD_CHANGE,
        ChangeClassification.RESOURCE_CHANGE,
        ChangeClassification.UNKNOWN,
    }
    return bool(claim.classifications) and set(claim.classifications) <= technical
