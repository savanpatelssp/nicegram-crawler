"""Add named Telegram channels, delivery attempts, and review workflow history.

Revision ID: 0004_telegram_review
Revises: 0003_report_deliveries
"""

import sqlalchemy as sa
from alembic import op

revision = "0004_telegram_review"
down_revision = "0003_report_deliveries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("notification_deliveries") as batch:
        batch.add_column(
            sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0")
        )
    with op.batch_alter_table("changelog_reports") as batch:
        batch.add_column(
            sa.Column(
                "workflow_status",
                sa.String(length=30),
                nullable=False,
                server_default="AI_ANALYZED",
            )
        )
    op.create_table(
        "report_workflow_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("report_id", sa.String(length=36), nullable=False),
        sa.Column("from_status", sa.String(length=30), nullable=False),
        sa.Column("to_status", sa.String(length=30), nullable=False),
        sa.Column("actor", sa.String(length=120), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["report_id"], ["changelog_reports.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_report_workflow_report",
        "report_workflow_events",
        ["report_id", "occurred_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_report_workflow_report", table_name="report_workflow_events")
    op.drop_table("report_workflow_events")
    with op.batch_alter_table("changelog_reports") as batch:
        batch.drop_column("workflow_status")
    with op.batch_alter_table("notification_deliveries") as batch:
        batch.drop_column("attempt_count")
