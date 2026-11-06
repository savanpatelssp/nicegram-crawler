"""Allow centralized notification delivery records for generated reports.

Revision ID: 0003_report_deliveries
Revises: 0002_monitoring
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_report_deliveries"
down_revision = "0002_monitoring"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("notification_deliveries") as batch:
        batch.alter_column(
            "event_id",
            existing_type=sa.String(36),
            nullable=True,
        )
        batch.add_column(sa.Column("report_id", sa.String(36), nullable=True))
        batch.create_foreign_key(
            "fk_deliveries_report_id",
            "changelog_reports",
            ["report_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch.create_check_constraint(
            "ck_delivery_event_or_report",
            "(event_id IS NOT NULL) != (report_id IS NOT NULL)",
        )


def downgrade() -> None:
    with op.batch_alter_table("notification_deliveries") as batch:
        batch.drop_constraint("ck_delivery_event_or_report", type_="check")
        batch.drop_constraint("fk_deliveries_report_id", type_="foreignkey")
        batch.drop_column("report_id")
        batch.alter_column(
            "event_id",
            existing_type=sa.String(36),
            nullable=False,
        )
