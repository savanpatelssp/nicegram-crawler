"""Persist public lockfile package versions for exact-version advisory checks."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_dependency_inventory"
down_revision: str | None = "0007_review_content_binding"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dependency_inventory",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "release_id",
            sa.String(36),
            sa.ForeignKey("releases.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("ecosystem", sa.String(80), nullable=False),
        sa.Column("package_name", sa.String(300), nullable=False),
        sa.Column("package_version", sa.String(160), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "release_id",
            "ecosystem",
            "package_name",
            "package_version",
            "source_sha256",
            name="uq_dependency_inventory_source_package",
        ),
    )
    op.create_index("ix_dependency_inventory_release", "dependency_inventory", ["release_id"])
    op.create_index(
        "ix_dependency_inventory_package",
        "dependency_inventory",
        ["ecosystem", "package_name", "package_version"],
    )


def downgrade() -> None:
    op.drop_index("ix_dependency_inventory_package", table_name="dependency_inventory")
    op.drop_index("ix_dependency_inventory_release", table_name="dependency_inventory")
    op.drop_table("dependency_inventory")
