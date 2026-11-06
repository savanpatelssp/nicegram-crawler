"""Auditable human approval workflow for AI-generated release reports."""

import hashlib
import json
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from nicegram_crawler.core.exceptions import NotificationError
from nicegram_crawler.database.models import ChangelogReport, ReportWorkflowEvent


class ReportWorkflowStatus(StrEnum):
    DRAFT = "DRAFT"
    AI_ANALYZED = "AI_ANALYZED"
    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    PUBLISHED = "PUBLISHED"


ALLOWED_TRANSITIONS: dict[ReportWorkflowStatus, frozenset[ReportWorkflowStatus]] = {
    ReportWorkflowStatus.DRAFT: frozenset({ReportWorkflowStatus.AI_ANALYZED}),
    ReportWorkflowStatus.AI_ANALYZED: frozenset({ReportWorkflowStatus.PENDING_REVIEW}),
    ReportWorkflowStatus.PENDING_REVIEW: frozenset(
        {ReportWorkflowStatus.APPROVED, ReportWorkflowStatus.REJECTED}
    ),
    ReportWorkflowStatus.APPROVED: frozenset({ReportWorkflowStatus.PUBLISHED}),
    ReportWorkflowStatus.REJECTED: frozenset(),
    ReportWorkflowStatus.PUBLISHED: frozenset(),
}


class ReportWorkflowService:
    """Validate each transition and append an immutable audit record."""

    def generated(self, session: Session, report: ChangelogReport) -> None:
        """Record the initial AI analysis transition when a report is generated."""
        self._transition(
            session,
            report,
            ReportWorkflowStatus.DRAFT,
            ReportWorkflowStatus.AI_ANALYZED,
            actor="crawl-ai",
            note="Evidence-linked release report generated.",
        )

    def submit_for_review(
        self, session: Session, report_id: str, *, actor: str = "cli"
    ) -> tuple[ChangelogReport, bool]:
        report = self._get_report(session, report_id)
        current = ReportWorkflowStatus(report.workflow_status)
        if current == ReportWorkflowStatus.PENDING_REVIEW:
            latest_submission = session.scalar(
                select(ReportWorkflowEvent)
                .where(
                    ReportWorkflowEvent.report_id == report.id,
                    ReportWorkflowEvent.to_status == ReportWorkflowStatus.PENDING_REVIEW.value,
                )
                .order_by(ReportWorkflowEvent.occurred_at.desc(), ReportWorkflowEvent.id.desc())
                .limit(1)
            )
            if (
                latest_submission is not None
                and latest_submission.content_sha256 == report_content_sha256(report)
            ):
                return report, False
            self._transition(
                session,
                report,
                current,
                current,
                actor=actor,
                note="The current report content was resubmitted for review.",
            )
            return report, True
        self._transition(
            session,
            report,
            current,
            ReportWorkflowStatus.PENDING_REVIEW,
            actor=actor,
            note="Submitted to the human review desk.",
        )
        return report, True

    def approve(
        self,
        session: Session,
        report_id: str,
        *,
        reviewer: str,
        reason: str,
    ) -> ChangelogReport:
        report = self._get_report(session, report_id)
        if not report.report_json.get("evidence_sufficient"):
            raise NotificationError("A report with insufficient evidence cannot be approved.")
        return self._transition(
            session,
            report,
            ReportWorkflowStatus.PENDING_REVIEW,
            ReportWorkflowStatus.APPROVED,
            actor=reviewer,
            note=reason,
        )

    def reject(
        self,
        session: Session,
        report_id: str,
        *,
        reviewer: str,
        reason: str,
    ) -> ChangelogReport:
        report = self._get_report(session, report_id)
        return self._transition(
            session,
            report,
            ReportWorkflowStatus.PENDING_REVIEW,
            ReportWorkflowStatus.REJECTED,
            actor=reviewer,
            note=reason,
        )

    def mark_published(self, session: Session, report_id: str) -> ChangelogReport:
        report = self._get_report(session, report_id)
        return self._transition(
            session,
            report,
            ReportWorkflowStatus.APPROVED,
            ReportWorkflowStatus.PUBLISHED,
            actor="telegram-publisher",
            note="Public changelog delivery completed.",
        )

    @staticmethod
    def history(session: Session, report_id: str) -> list[ReportWorkflowEvent]:
        return list(
            session.scalars(
                select(ReportWorkflowEvent)
                .where(ReportWorkflowEvent.report_id == report_id)
                .order_by(ReportWorkflowEvent.occurred_at, ReportWorkflowEvent.id)
            ).all()
        )

    def _transition(
        self,
        session: Session,
        report: ChangelogReport,
        expected: ReportWorkflowStatus,
        target: ReportWorkflowStatus,
        *,
        actor: str,
        note: str | None,
    ) -> ChangelogReport:
        try:
            current = ReportWorkflowStatus(report.workflow_status)
        except ValueError as exc:
            raise NotificationError("Report has an unknown workflow status.") from exc
        if current != expected:
            raise NotificationError(
                f"Report transition requires {expected.value}; current status is {current.value}."
            )
        resubmission = (
            current == ReportWorkflowStatus.PENDING_REVIEW
            and target == ReportWorkflowStatus.PENDING_REVIEW
        )
        if target not in ALLOWED_TRANSITIONS[current] and not resubmission:
            raise NotificationError(
                f"Report transition {current.value} -> {target.value} is not allowed."
            )
        content_hash = report_content_sha256(report)
        if target == ReportWorkflowStatus.APPROVED:
            submitted = session.scalar(
                select(ReportWorkflowEvent)
                .where(
                    ReportWorkflowEvent.report_id == report.id,
                    ReportWorkflowEvent.to_status == ReportWorkflowStatus.PENDING_REVIEW.value,
                )
                .order_by(ReportWorkflowEvent.occurred_at.desc(), ReportWorkflowEvent.id.desc())
                .limit(1)
            )
            if submitted is None or submitted.content_sha256 != content_hash:
                raise NotificationError(
                    "Report content changed after review submission; "
                    "submit the current version again."
                )
        if target == ReportWorkflowStatus.PUBLISHED:
            approved = session.scalar(
                select(ReportWorkflowEvent)
                .where(
                    ReportWorkflowEvent.report_id == report.id,
                    ReportWorkflowEvent.to_status == ReportWorkflowStatus.APPROVED.value,
                )
                .order_by(ReportWorkflowEvent.occurred_at.desc(), ReportWorkflowEvent.id.desc())
                .limit(1)
            )
            if approved is None or approved.content_sha256 != content_hash:
                raise NotificationError(
                    "Approved report content changed; a new review is required."
                )
        normalized_actor = actor.strip()
        if not normalized_actor or len(normalized_actor) > 120:
            raise NotificationError("A reviewer identity of 1 to 120 characters is required.")
        normalized_note = note.strip() if note else None
        if normalized_note is not None and len(normalized_note) > 2_000:
            raise NotificationError("Review reason must not exceed 2000 characters.")
        report.workflow_status = target.value
        session.add(
            ReportWorkflowEvent(
                report_id=report.id,
                from_status=current.value,
                to_status=target.value,
                actor=normalized_actor,
                note=normalized_note,
                content_sha256=content_hash,
            )
        )
        session.flush()
        return report

    @staticmethod
    def _get_report(session: Session, report_id: str) -> ChangelogReport:
        report = session.get(ChangelogReport, report_id)
        if report is None:
            raise NotificationError("Changelog report was not found.")
        return report


def report_content_sha256(report: ChangelogReport) -> str:
    """Return a stable digest over all report content that can influence delivery."""
    content = json.dumps(
        {"markdown_content": report.markdown_content, "report_json": report.report_json},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(content.encode("utf-8")).hexdigest()
