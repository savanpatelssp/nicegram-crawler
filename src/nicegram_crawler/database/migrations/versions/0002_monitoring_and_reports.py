"""Add monitoring checkpoints, release artifact metadata, and report history.

Revision ID: 0002_monitoring
Revises: 0001_initial
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_monitoring"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Extend Phase 0 tables without rewriting historical rows."""
    with op.batch_alter_table("sources") as batch:
        batch.add_column(
            sa.Column("collector_type", sa.String(40), nullable=False, server_default="website")
        )
        batch.add_column(
            sa.Column("poll_interval_seconds", sa.Integer(), nullable=False, server_default="86400")
        )
        batch.add_column(sa.Column("config_json", sa.JSON(), nullable=False, server_default="{}"))
    with op.batch_alter_table("crawls") as batch:
        batch.add_column(
            sa.Column("run_id", sa.String(36), nullable=False, server_default="legacy")
        )
        batch.create_index("ix_crawls_run_id", ["run_id"])
    with op.batch_alter_table("releases") as batch:
        batch.add_column(
            sa.Column(
                "source_id",
                sa.String(200),
                sa.ForeignKey("sources.id", ondelete="SET NULL", name="fk_releases_source_id"),
            )
        )
        batch.add_column(sa.Column("commit_sha", sa.String(64)))
        batch.add_column(sa.Column("artifact_url", sa.Text()))
        batch.add_column(sa.Column("artifact_sha256", sa.String(64)))
        batch.add_column(sa.Column("artifact_size", sa.BigInteger()))
        batch.add_column(sa.Column("version_code", sa.Integer()))
    op.create_table(
        "changelog_reports",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "release_id",
            sa.String(36),
            sa.ForeignKey("releases.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "previous_release_id",
            sa.String(36),
            sa.ForeignKey("releases.id", ondelete="SET NULL"),
        ),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("markdown_content", sa.Text(), nullable=False),
        sa.Column("report_json", sa.JSON(), nullable=False),
        sa.Column("evidence_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_changelog_reports_release", "changelog_reports", ["release_id", "created_at"]
    )


def downgrade() -> None:
    """Remove the Phase 1 monitoring extension while retaining Phase 0 history."""
    op.drop_index("ix_changelog_reports_release", table_name="changelog_reports")
    op.drop_table("changelog_reports")
    with op.batch_alter_table("releases") as batch:
        batch.drop_column("version_code")
        batch.drop_column("artifact_size")
        batch.drop_column("artifact_sha256")
        batch.drop_column("artifact_url")
        batch.drop_column("commit_sha")
        batch.drop_column("source_id")
    with op.batch_alter_table("crawls") as batch:
        batch.drop_index("ix_crawls_run_id")
        batch.drop_column("run_id")
    with op.batch_alter_table("sources") as batch:
        batch.drop_column("config_json")
        batch.drop_column("poll_interval_seconds")
        batch.drop_column("collector_type")
