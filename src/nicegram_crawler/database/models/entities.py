"""Normalized database tables; binary content is always stored outside SQLite."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utc_now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Declarative base shared with Alembic migrations."""


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[str] = mapped_column(String(200), primary_key=True)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    platform: Mapped[str] = mapped_column(String(80), nullable=False)
    collector_type: Mapped[str] = mapped_column(String(40), nullable=False, default="website")
    url: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    poll_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=86400)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class Crawl(Base):
    __tablename__ = "crawls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    run_id: Mapped[str] = mapped_column(
        String(36), nullable=False, default=lambda: str(uuid4()), index=True
    )
    source_id: Mapped[str | None] = mapped_column(ForeignKey("sources.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="RUNNING")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_summary: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (Index("ix_crawls_source_started", "source_id", "started_at"),)


class Snapshot(Base):
    __tablename__ = "snapshots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    source_id: Mapped[str] = mapped_column(
        ForeignKey("sources.id", ondelete="RESTRICT"), nullable=False
    )
    crawl_id: Mapped[str | None] = mapped_column(ForeignKey("crawls.id", ondelete="SET NULL"))
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    content_path: Mapped[str] = mapped_column(Text, nullable=False)
    content_length: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mime_type: Mapped[str | None] = mapped_column(String(255))
    version: Mapped[str | None] = mapped_column(String(120))
    previous_snapshot_id: Mapped[str | None] = mapped_column(
        ForeignKey("snapshots.id", ondelete="SET NULL")
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (Index("ix_snapshots_source_captured", "source_id", "captured_at"),)


@event.listens_for(Snapshot, "before_update")
def prevent_snapshot_update(*_: object) -> None:
    """Snapshot metadata is historical evidence and cannot be edited in place."""
    raise ValueError("Snapshot records are immutable; create a new snapshot instead.")


@event.listens_for(Snapshot, "before_delete")
def prevent_snapshot_delete(*_: object) -> None:
    """Historical snapshot records cannot be deleted through the ORM."""
    raise ValueError("Snapshot records are immutable and cannot be deleted.")


class ChangeEventRecord(Base):
    __tablename__ = "change_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    dedupe_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    source_id: Mapped[str] = mapped_column(
        ForeignKey("sources.id", ondelete="RESTRICT"), nullable=False
    )
    platform: Mapped[str] = mapped_column(String(80), nullable=False)
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    previous_artifact_ref: Mapped[str | None] = mapped_column(Text)
    current_artifact_ref: Mapped[str | None] = mapped_column(Text)
    previous_sha256: Mapped[str | None] = mapped_column(String(64))
    current_sha256: Mapped[str | None] = mapped_column(String(64))
    added_items: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    modified_items: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    removed_items: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="DETECTED")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )
    __table_args__ = (Index("ix_events_source_status", "source_id", "status"),)


class EvidenceRecord(Base):
    __tablename__ = "evidence_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    event_id: Mapped[str] = mapped_column(
        ForeignKey("change_events.id", ondelete="CASCADE"), nullable=False
    )
    evidence_type: Mapped[str] = mapped_column(String(80), nullable=False)
    uri: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str | None] = mapped_column(String(64))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (Index("ix_evidence_event", "event_id"),)


class Release(Base):
    __tablename__ = "releases"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    platform: Mapped[str] = mapped_column(String(80), nullable=False)
    version: Mapped[str] = mapped_column(String(120), nullable=False)
    source_id: Mapped[str | None] = mapped_column(ForeignKey("sources.id", ondelete="SET NULL"))
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_url: Mapped[str | None] = mapped_column(Text)
    artifact_url: Mapped[str | None] = mapped_column(Text)
    artifact_sha256: Mapped[str | None] = mapped_column(String(64))
    artifact_size: Mapped[int | None] = mapped_column(BigInteger)
    version_code: Mapped[int | None] = mapped_column(Integer)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (UniqueConstraint("platform", "version", name="uq_release_platform_version"),)


class DependencyInventory(Base):
    """Immutable package/version observations extracted from a public lockfile."""

    __tablename__ = "dependency_inventory"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    release_id: Mapped[str] = mapped_column(
        ForeignKey("releases.id", ondelete="RESTRICT"), nullable=False
    )
    ecosystem: Mapped[str] = mapped_column(String(80), nullable=False)
    package_name: Mapped[str] = mapped_column(String(300), nullable=False)
    package_version: Mapped[str] = mapped_column(String(160), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (
        UniqueConstraint(
            "release_id",
            "ecosystem",
            "package_name",
            "package_version",
            "source_sha256",
            name="uq_dependency_inventory_source_package",
        ),
        Index("ix_dependency_inventory_release", "release_id"),
        Index("ix_dependency_inventory_package", "ecosystem", "package_name", "package_version"),
    )


class ReleaseDNAProfile(Base):
    """Immutable normalized technical profile generated from one stored release."""

    __tablename__ = "release_dna_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    release_id: Mapped[str] = mapped_column(
        ForeignKey("releases.id", ondelete="RESTRICT"), nullable=False
    )
    profile_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    profile_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    confidence: Mapped[str] = mapped_column(String(20), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (
        UniqueConstraint("release_id", "profile_hash", name="uq_release_dna_profile_hash"),
        Index("ix_release_dna_release_generated", "release_id", "generated_at"),
    )


class FeatureObservation(Base):
    """Evidence-backed feature lifecycle observation for one platform release."""

    __tablename__ = "feature_observations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    feature_key: Mapped[str] = mapped_column(String(160), nullable=False)
    feature_name: Mapped[str] = mapped_column(String(300), nullable=False)
    platform: Mapped[str] = mapped_column(String(20), nullable=False)
    release_id: Mapped[str] = mapped_column(
        ForeignKey("releases.id", ondelete="RESTRICT"), nullable=False
    )
    lifecycle_state: Mapped[str] = mapped_column(String(30), nullable=False)
    confidence: Mapped[str] = mapped_column(String(20), nullable=False)
    detection_method: Mapped[str] = mapped_column(String(40), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (
        UniqueConstraint("feature_key", "release_id", name="uq_feature_release_observation"),
        Index("ix_feature_observations_platform_key", "platform", "feature_key"),
        Index("ix_feature_observations_release", "release_id"),
    )


class SecurityFinding(Base):
    """Persisted security observation with explicit evidence and confidence."""

    __tablename__ = "security_findings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    release_id: Mapped[str | None] = mapped_column(ForeignKey("releases.id", ondelete="SET NULL"))
    platform: Mapped[str] = mapped_column(String(20), nullable=False)
    category: Mapped[str] = mapped_column(String(80), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="POTENTIAL")
    affected_component: Mapped[str | None] = mapped_column(String(300))
    advisory_id: Mapped[str | None] = mapped_column(String(120))
    advisory_url: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[str] = mapped_column(String(20), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    recommendation: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (
        Index("ix_security_findings_platform_severity", "platform", "severity"),
        Index("ix_security_findings_release", "release_id"),
    )


class ParitySnapshot(Base):
    """Historical comparison of an evidence-backed feature across platforms."""

    __tablename__ = "parity_snapshots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    feature_key: Mapped[str] = mapped_column(String(160), nullable=False)
    classification: Mapped[str] = mapped_column(String(40), nullable=False)
    android_observation_id: Mapped[str | None] = mapped_column(
        ForeignKey("feature_observations.id", ondelete="SET NULL")
    )
    ios_observation_id: Mapped[str | None] = mapped_column(
        ForeignKey("feature_observations.id", ondelete="SET NULL")
    )
    android_state: Mapped[str] = mapped_column(String(30), nullable=False, default="UNKNOWN")
    ios_state: Mapped[str] = mapped_column(String(30), nullable=False, default="UNKNOWN")
    confidence: Mapped[str] = mapped_column(String(20), nullable=False)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    compared_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (Index("ix_parity_snapshots_feature_compared", "feature_key", "compared_at"),)


class IntelligenceQuery(Base):
    """Stored deterministic search question and its evidence-linked result set."""

    __tablename__ = "intelligence_queries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    answer_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    evidence_sufficient: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (Index("ix_intelligence_queries_created", "created_at"),)


class AIAnalysis(Base):
    __tablename__ = "ai_analyses"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    event_id: Mapped[str] = mapped_column(
        ForeignKey("change_events.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    output_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(16, 10))
    error_summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (Index("ix_ai_analyses_event", "event_id"),)


class PipelineRun(Base):
    """Durable status record for one automatic monitoring/intelligence cycle."""

    __tablename__ = "pipeline_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="RUNNING")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    summary_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    error_summary: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (Index("ix_pipeline_runs_started", "started_at"),)


class PipelineJob(Base):
    """Idempotent event-analysis or release-report work that survives restarts."""

    __tablename__ = "pipeline_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    job_key: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    event_id: Mapped[str | None] = mapped_column(ForeignKey("change_events.id", ondelete="CASCADE"))
    release_id: Mapped[str | None] = mapped_column(ForeignKey("releases.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="PENDING")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    report_id: Mapped[str | None] = mapped_column(
        ForeignKey("changelog_reports.id", ondelete="SET NULL")
    )
    error_summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        Index("ix_pipeline_jobs_status_available", "status", "available_at"),
        CheckConstraint(
            "(event_id IS NOT NULL) != (release_id IS NOT NULL)",
            name="ck_pipeline_job_event_or_release",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_pipeline_job_attempt_count"),
    )


class PipelineLease(Base):
    """Database-backed single-worker lease for the automatic scheduler."""

    __tablename__ = "pipeline_leases"

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class ChangelogEntry(Base):
    __tablename__ = "changelog_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    release_id: Mapped[str | None] = mapped_column(ForeignKey("releases.id", ondelete="SET NULL"))
    event_id: Mapped[str] = mapped_column(
        ForeignKey("change_events.id", ondelete="RESTRICT"), nullable=False
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[str] = mapped_column(String(30), nullable=False)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (UniqueConstraint("event_id", "text", name="uq_changelog_event_text"),)


class NotificationDelivery(Base):
    __tablename__ = "notification_deliveries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    event_id: Mapped[str | None] = mapped_column(
        ForeignKey("change_events.id", ondelete="CASCADE"), nullable=True
    )
    report_id: Mapped[str | None] = mapped_column(
        ForeignKey("changelog_reports.id", ondelete="CASCADE"), nullable=True
    )
    pipeline_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("pipeline_runs.id", ondelete="RESTRICT"), nullable=True
    )
    security_finding_id: Mapped[str | None] = mapped_column(
        ForeignKey("security_findings.id", ondelete="RESTRICT"), nullable=True
    )
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    target: Mapped[str] = mapped_column(String(255), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    external_message_id: Mapped[str | None] = mapped_column(String(255))
    error_summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        Index("ix_deliveries_event", "event_id"),
        Index("ix_deliveries_pipeline_run", "pipeline_run_id"),
        Index("ix_deliveries_security_finding", "security_finding_id"),
        CheckConstraint(
            "(CASE WHEN event_id IS NOT NULL THEN 1 ELSE 0 END + "
            "CASE WHEN report_id IS NOT NULL THEN 1 ELSE 0 END + "
            "CASE WHEN pipeline_run_id IS NOT NULL THEN 1 ELSE 0 END + "
            "CASE WHEN security_finding_id IS NOT NULL THEN 1 ELSE 0 END) = 1",
            name="ck_delivery_exactly_one_object",
        ),
    )


class ChangelogReport(Base):
    __tablename__ = "changelog_reports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    release_id: Mapped[str] = mapped_column(
        ForeignKey("releases.id", ondelete="RESTRICT"), nullable=False
    )
    previous_release_id: Mapped[str | None] = mapped_column(
        ForeignKey("releases.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    workflow_status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="AI_ANALYZED", server_default="AI_ANALYZED"
    )
    markdown_content: Mapped[str] = mapped_column(Text, nullable=False)
    report_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    evidence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (Index("ix_changelog_reports_release", "release_id", "created_at"),)


class ReportWorkflowEvent(Base):
    """Append-only audit entry for human changelog review and publication transitions."""

    __tablename__ = "report_workflow_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    report_id: Mapped[str] = mapped_column(
        ForeignKey("changelog_reports.id", ondelete="RESTRICT"), nullable=False
    )
    from_status: Mapped[str] = mapped_column(String(30), nullable=False)
    to_status: Mapped[str] = mapped_column(String(30), nullable=False)
    actor: Mapped[str] = mapped_column(String(120), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    __table_args__ = (Index("ix_report_workflow_report", "report_id", "occurred_at"),)


@event.listens_for(ReportWorkflowEvent, "before_update")
def prevent_workflow_event_update(*_: object) -> None:
    """Review history is append-only."""
    raise ValueError("Report workflow history is immutable.")


@event.listens_for(ReportWorkflowEvent, "before_delete")
def prevent_workflow_event_delete(*_: object) -> None:
    """Review history is append-only."""
    raise ValueError("Report workflow history cannot be deleted.")
