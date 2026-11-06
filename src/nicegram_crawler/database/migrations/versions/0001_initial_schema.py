"""Create the original Phase 0 schema (kept frozen for migration history).

Revision ID: 0001_initial
Revises:
"""

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the exact Phase 0 schema, without consulting current ORM metadata."""
    op.create_table(
        "sources",
        sa.Column("id", sa.String(200), primary_key=True),
        sa.Column("name", sa.String(300), nullable=False),
        sa.Column("platform", sa.String(80), nullable=False),
        sa.Column("url", sa.Text()),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "crawls",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("source_id", sa.String(200), sa.ForeignKey("sources.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("error_summary", sa.Text()),
    )
    op.create_index("ix_crawls_source_started", "crawls", ["source_id", "started_at"])
    op.create_table(
        "snapshots",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "source_id",
            sa.String(200),
            sa.ForeignKey("sources.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("crawl_id", sa.String(36), sa.ForeignKey("crawls.id", ondelete="SET NULL")),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("content_path", sa.Text(), nullable=False),
        sa.Column("content_length", sa.BigInteger(), nullable=False),
        sa.Column("mime_type", sa.String(255)),
        sa.Column("version", sa.String(120)),
        sa.Column(
            "previous_snapshot_id",
            sa.String(36),
            sa.ForeignKey("snapshots.id", ondelete="SET NULL"),
        ),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_snapshots_sha256", "snapshots", ["sha256"])
    op.create_index("ix_snapshots_source_captured", "snapshots", ["source_id", "captured_at"])
    op.create_table(
        "change_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("dedupe_key", sa.String(64), nullable=False, unique=True),
        sa.Column(
            "source_id",
            sa.String(200),
            sa.ForeignKey("sources.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("platform", sa.String(80), nullable=False),
        sa.Column("category", sa.String(100), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("previous_artifact_ref", sa.Text()),
        sa.Column("current_artifact_ref", sa.Text()),
        sa.Column("previous_sha256", sa.String(64)),
        sa.Column("current_sha256", sa.String(64)),
        sa.Column("added_items", sa.JSON(), nullable=False),
        sa.Column("modified_items", sa.JSON(), nullable=False),
        sa.Column("removed_items", sa.JSON(), nullable=False),
        sa.Column("evidence_refs", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_events_source_status", "change_events", ["source_id", "status"])
    op.create_table(
        "evidence_records",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "event_id",
            sa.String(36),
            sa.ForeignKey("change_events.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("evidence_type", sa.String(80), nullable=False),
        sa.Column("uri", sa.Text()),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(64)),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_evidence_event", "evidence_records", ["event_id"])
    op.create_table(
        "releases",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("platform", sa.String(80), nullable=False),
        sa.Column("version", sa.String(120), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column("source_url", sa.Text()),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("platform", "version", name="uq_release_platform_version"),
    )
    op.create_table(
        "ai_analyses",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "event_id",
            sa.String(36),
            sa.ForeignKey("change_events.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(100), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("output_json", sa.JSON()),
        sa.Column("prompt_tokens", sa.Integer()),
        sa.Column("completion_tokens", sa.Integer()),
        sa.Column("error_summary", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ai_analyses_event", "ai_analyses", ["event_id"])
    op.create_table(
        "changelog_entries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("release_id", sa.String(36), sa.ForeignKey("releases.id", ondelete="SET NULL")),
        sa.Column(
            "event_id",
            sa.String(36),
            sa.ForeignKey("change_events.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("confidence", sa.String(30), nullable=False),
        sa.Column("evidence_refs", sa.JSON(), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("event_id", "text", name="uq_changelog_event_text"),
    )
    op.create_table(
        "notification_deliveries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "event_id",
            sa.String(36),
            sa.ForeignKey("change_events.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("channel", sa.String(40), nullable=False),
        sa.Column("target", sa.String(255), nullable=False),
        sa.Column("idempotency_key", sa.String(64), nullable=False, unique=True),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("external_message_id", sa.String(255)),
        sa.Column("error_summary", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_deliveries_event", "notification_deliveries", ["event_id"])


def downgrade() -> None:
    """Drop the Phase 0 schema in dependency order."""
    op.drop_table("notification_deliveries")
    op.drop_table("changelog_entries")
    op.drop_index("ix_ai_analyses_event", table_name="ai_analyses")
    op.drop_table("ai_analyses")
    op.drop_table("releases")
    op.drop_index("ix_evidence_event", table_name="evidence_records")
    op.drop_table("evidence_records")
    op.drop_index("ix_events_source_status", table_name="change_events")
    op.drop_table("change_events")
    op.drop_index("ix_snapshots_source_captured", table_name="snapshots")
    op.drop_index("ix_snapshots_sha256", table_name="snapshots")
    op.drop_table("snapshots")
    op.drop_index("ix_crawls_source_started", table_name="crawls")
    op.drop_table("crawls")
    op.drop_table("sources")
