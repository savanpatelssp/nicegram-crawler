"""Add evidence-linked release, feature, security, parity, and search history."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_intelligence_foundation"
down_revision: str | None = "0005_automatic_pipeline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "release_dna_profiles",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "release_id",
            sa.String(36),
            sa.ForeignKey("releases.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("profile_hash", sa.String(64), nullable=False),
        sa.Column("profile_json", sa.JSON(), nullable=False),
        sa.Column("evidence_refs", sa.JSON(), nullable=False),
        sa.Column("confidence", sa.String(20), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("release_id", "profile_hash", name="uq_release_dna_profile_hash"),
    )
    op.create_index(
        "ix_release_dna_release_generated", "release_dna_profiles", ["release_id", "generated_at"]
    )

    op.create_table(
        "feature_observations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("feature_key", sa.String(160), nullable=False),
        sa.Column("feature_name", sa.String(300), nullable=False),
        sa.Column("platform", sa.String(20), nullable=False),
        sa.Column(
            "release_id",
            sa.String(36),
            sa.ForeignKey("releases.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("lifecycle_state", sa.String(30), nullable=False),
        sa.Column("confidence", sa.String(20), nullable=False),
        sa.Column("detection_method", sa.String(40), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("evidence_refs", sa.JSON(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("feature_key", "release_id", name="uq_feature_release_observation"),
    )
    op.create_index(
        "ix_feature_observations_platform_key", "feature_observations", ["platform", "feature_key"]
    )
    op.create_index("ix_feature_observations_release", "feature_observations", ["release_id"])

    op.create_table(
        "security_findings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
        sa.Column("release_id", sa.String(36), sa.ForeignKey("releases.id", ondelete="SET NULL")),
        sa.Column("platform", sa.String(20), nullable=False),
        sa.Column("category", sa.String(80), nullable=False),
        sa.Column("severity", sa.String(20), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("affected_component", sa.String(300)),
        sa.Column("advisory_id", sa.String(120)),
        sa.Column("advisory_url", sa.Text()),
        sa.Column("confidence", sa.String(20), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("recommendation", sa.Text(), nullable=False),
        sa.Column("evidence_refs", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_security_findings_platform_severity", "security_findings", ["platform", "severity"]
    )
    op.create_index("ix_security_findings_release", "security_findings", ["release_id"])

    op.create_table(
        "parity_snapshots",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("snapshot_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("feature_key", sa.String(160), nullable=False),
        sa.Column("classification", sa.String(40), nullable=False),
        sa.Column(
            "android_observation_id",
            sa.String(36),
            sa.ForeignKey("feature_observations.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "ios_observation_id",
            sa.String(36),
            sa.ForeignKey("feature_observations.id", ondelete="SET NULL"),
        ),
        sa.Column("android_state", sa.String(30), nullable=False),
        sa.Column("ios_state", sa.String(30), nullable=False),
        sa.Column("confidence", sa.String(20), nullable=False),
        sa.Column("evidence_refs", sa.JSON(), nullable=False),
        sa.Column("compared_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_parity_snapshots_feature_compared", "parity_snapshots", ["feature_key", "compared_at"]
    )

    op.create_table(
        "intelligence_queries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("answer_json", sa.JSON(), nullable=False),
        sa.Column("evidence_refs", sa.JSON(), nullable=False),
        sa.Column("evidence_sufficient", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_intelligence_queries_created", "intelligence_queries", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_intelligence_queries_created", table_name="intelligence_queries")
    op.drop_table("intelligence_queries")
    op.drop_index("ix_parity_snapshots_feature_compared", table_name="parity_snapshots")
    op.drop_table("parity_snapshots")
    op.drop_index("ix_security_findings_release", table_name="security_findings")
    op.drop_index("ix_security_findings_platform_severity", table_name="security_findings")
    op.drop_table("security_findings")
    op.drop_index("ix_feature_observations_release", table_name="feature_observations")
    op.drop_index("ix_feature_observations_platform_key", table_name="feature_observations")
    op.drop_table("feature_observations")
    op.drop_index("ix_release_dna_release_generated", table_name="release_dna_profiles")
    op.drop_table("release_dna_profiles")
