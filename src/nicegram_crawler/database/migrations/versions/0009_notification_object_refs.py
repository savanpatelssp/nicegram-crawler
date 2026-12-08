"""Bind internal notification deliveries to pipeline runs and security findings."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_notification_object_refs"
down_revision: str | None = "0008_dependency_inventory"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("notification_deliveries") as batch:
        batch.drop_constraint("ck_delivery_event_or_report", type_="check")
        batch.add_column(sa.Column("pipeline_run_id", sa.String(36), nullable=True))
        batch.add_column(sa.Column("security_finding_id", sa.String(36), nullable=True))
        batch.create_foreign_key(
            "fk_deliveries_pipeline_run_id",
            "pipeline_runs",
            ["pipeline_run_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch.create_foreign_key(
            "fk_deliveries_security_finding_id",
            "security_findings",
            ["security_finding_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch.create_check_constraint(
            "ck_delivery_exactly_one_object",
            "(CASE WHEN event_id IS NOT NULL THEN 1 ELSE 0 END + "
            "CASE WHEN report_id IS NOT NULL THEN 1 ELSE 0 END + "
            "CASE WHEN pipeline_run_id IS NOT NULL THEN 1 ELSE 0 END + "
            "CASE WHEN security_finding_id IS NOT NULL THEN 1 ELSE 0 END) = 1",
        )
    op.create_index(
        "ix_deliveries_pipeline_run", "notification_deliveries", ["pipeline_run_id"]
    )
    op.create_index(
        "ix_deliveries_security_finding", "notification_deliveries", ["security_finding_id"]
    )


def downgrade() -> None:
    bind = op.get_bind()
    in_use: int = int(bind.execute(
        sa.text(
            "SELECT count(*) FROM notification_deliveries "
            "WHERE pipeline_run_id IS NOT NULL OR security_finding_id IS NOT NULL"
        )
    ).scalar_one())
    if in_use:
        raise RuntimeError(
            "Cannot remove notification object references while deliveries use them."
        )
    op.drop_index("ix_deliveries_security_finding", table_name="notification_deliveries")
    op.drop_index("ix_deliveries_pipeline_run", table_name="notification_deliveries")
    with op.batch_alter_table("notification_deliveries") as batch:
        batch.drop_constraint("ck_delivery_exactly_one_object", type_="check")
        batch.drop_constraint("fk_deliveries_security_finding_id", type_="foreignkey")
        batch.drop_constraint("fk_deliveries_pipeline_run_id", type_="foreignkey")
        batch.drop_column("security_finding_id")
        batch.drop_column("pipeline_run_id")
        batch.create_check_constraint(
            "ck_delivery_event_or_report",
            "(event_id IS NOT NULL) != (report_id IS NOT NULL)",
        )
