"""Persist automatic release-intelligence work and provider cost."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_automatic_pipeline"
down_revision: str | None = "0004_telegram_review"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ai_analyses", sa.Column("cost_usd", sa.Numeric(16, 10), nullable=True))
    op.create_table(
        "pipeline_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("summary_json", sa.JSON(), nullable=False),
        sa.Column("error_summary", sa.Text(), nullable=True),
    )
    op.create_index("ix_pipeline_runs_started", "pipeline_runs", ["started_at"])
    op.create_table(
        "pipeline_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_key", sa.String(100), nullable=False, unique=True),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("event_id", sa.String(36), sa.ForeignKey("change_events.id", ondelete="CASCADE")),
        sa.Column("release_id", sa.String(36), sa.ForeignKey("releases.id", ondelete="CASCADE")),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "report_id",
            sa.String(36),
            sa.ForeignKey("changelog_reports.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(event_id IS NOT NULL) != (release_id IS NOT NULL)",
            name="ck_pipeline_job_event_or_release",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="ck_pipeline_job_attempt_count"),
    )
    op.create_index(
        "ix_pipeline_jobs_status_available", "pipeline_jobs", ["status", "available_at"]
    )
    op.create_table(
        "pipeline_leases",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("owner_id", sa.String(36), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("pipeline_leases")
    op.drop_index("ix_pipeline_jobs_status_available", table_name="pipeline_jobs")
    op.drop_table("pipeline_jobs")
    op.drop_index("ix_pipeline_runs_started", table_name="pipeline_runs")
    op.drop_table("pipeline_runs")
    op.drop_column("ai_analyses", "cost_usd")
