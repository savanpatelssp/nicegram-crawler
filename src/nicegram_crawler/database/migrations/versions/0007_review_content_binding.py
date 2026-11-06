"""Bind each new report review transition to the content that was inspected."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_review_content_binding"
down_revision: str | None = "0006_intelligence_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "report_workflow_events",
        sa.Column("content_sha256", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("report_workflow_events", "content_sha256")
