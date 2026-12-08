from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from nicegram_crawler.database.session import create_database_engine


def test_alembic_initial_schema_and_sqlite_foreign_keys(tmp_path: Path, monkeypatch) -> None:
    database_path = tmp_path / "crawler.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database_path}")
    project_root = Path(__file__).resolve().parents[2]
    command.upgrade(Config(str(project_root / "alembic.ini")), "head")

    engine = create_database_engine(f"sqlite:///{database_path}")
    try:
        tables = set(inspect(engine).get_table_names())
        assert {
            "sources",
            "crawls",
            "snapshots",
            "change_events",
            "evidence_records",
            "releases",
            "ai_analyses",
            "changelog_entries",
            "notification_deliveries",
            "changelog_reports",
            "report_workflow_events",
            "pipeline_runs",
            "pipeline_jobs",
            "pipeline_leases",
            "release_dna_profiles",
            "feature_observations",
            "security_findings",
            "parity_snapshots",
            "intelligence_queries",
            "dependency_inventory",
            "alembic_version",
        } <= tables
        analysis_columns = {
            column["name"]: column for column in inspect(engine).get_columns("ai_analyses")
        }
        assert analysis_columns["cost_usd"]["nullable"] is True
        delivery_columns = {
            column["name"]: column
            for column in inspect(engine).get_columns("notification_deliveries")
        }
        assert delivery_columns["event_id"]["nullable"] is True
        assert delivery_columns["report_id"]["nullable"] is True
        assert delivery_columns["pipeline_run_id"]["nullable"] is True
        assert delivery_columns["security_finding_id"]["nullable"] is True
        assert delivery_columns["attempt_count"]["nullable"] is False
        report_columns = {
            column["name"]: column for column in inspect(engine).get_columns("changelog_reports")
        }
        assert report_columns["workflow_status"]["nullable"] is False
        workflow_columns = {
            column["name"]: column
            for column in inspect(engine).get_columns("report_workflow_events")
        }
        assert workflow_columns["content_sha256"]["nullable"] is True
        dependency_columns = {
            column["name"]: column for column in inspect(engine).get_columns("dependency_inventory")
        }
        assert dependency_columns["source_sha256"]["nullable"] is False
        assert dependency_columns["package_version"]["nullable"] is False
        dependency_indexes = {
            index["name"] for index in inspect(engine).get_indexes("dependency_inventory")
        }
        assert dependency_indexes == {
            "ix_dependency_inventory_release",
            "ix_dependency_inventory_package",
        }
        assert any(
            foreign_key["referred_table"] == "releases"
            for foreign_key in inspect(engine).get_foreign_keys("dependency_inventory")
        )
        assert any(
            foreign_key["referred_table"] == "changelog_reports"
            for foreign_key in inspect(engine).get_foreign_keys("notification_deliveries")
        )
        assert {
            foreign_key["referred_table"]
            for foreign_key in inspect(engine).get_foreign_keys("notification_deliveries")
        } >= {"pipeline_runs", "security_findings"}
        with engine.connect() as connection:
            assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
    finally:
        engine.dispose()


def test_automatic_pipeline_migration_preserves_existing_reports_and_deliveries(
    tmp_path: Path, monkeypatch
) -> None:
    database_path = tmp_path / "upgrade-preserves.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database_path}")
    project_root = Path(__file__).resolve().parents[2]
    config = Config(str(project_root / "alembic.ini"))
    command.upgrade(config, "0003_report_deliveries")

    engine = create_database_engine(f"sqlite:///{database_path}")
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO releases "
                    "(id, platform, version, metadata_json, created_at) "
                    "VALUES (:id, 'android', '9.9', '{}', '2026-01-01T00:00:00')"
                ),
                {"id": "release-preserved"},
            )
            connection.execute(
                text(
                    "INSERT INTO changelog_reports "
                    "(id, release_id, previous_release_id, status, markdown_content, "
                    "report_json, evidence_count, created_at) VALUES "
                    "('report-preserved', 'release-preserved', NULL, 'EVIDENCE_LINKED', "
                    "'# preserved', '{\"evidence_sufficient\": true}', 1, "
                    "'2026-01-01T00:00:00')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO notification_deliveries "
                    "(id, event_id, report_id, channel, target, idempotency_key, status, "
                    "content_sha256, external_message_id, error_summary, created_at, delivered_at) "
                    "VALUES ('delivery-preserved', NULL, 'report-preserved', 'telegram', "
                    "'@legacy_channel', :key, 'DELIVERED', :digest, '42', NULL, "
                    "'2026-01-01T00:00:00', '2026-01-01T00:01:00')"
                ),
                {"key": "k" * 64, "digest": "d" * 64},
            )

        command.upgrade(config, "head")
        with engine.connect() as connection:
            report = connection.execute(
                text(
                    "SELECT id, status, workflow_status, markdown_content FROM changelog_reports "
                    "WHERE id = 'report-preserved'"
                )
            ).one()
            delivery = connection.execute(
                text(
                    "SELECT id, status, attempt_count, target, external_message_id "
                    "FROM notification_deliveries WHERE id = 'delivery-preserved'"
                )
            ).one()
        assert tuple(report) == (
            "report-preserved",
            "EVIDENCE_LINKED",
            "AI_ANALYZED",
            "# preserved",
        )
        assert tuple(delivery) == (
            "delivery-preserved",
            "DELIVERED",
            0,
            "@legacy_channel",
            "42",
        )
        assert set(inspect(engine).get_table_names()) >= {
            "pipeline_runs",
            "pipeline_jobs",
            "pipeline_leases",
            "release_dna_profiles",
            "feature_observations",
            "security_findings",
            "parity_snapshots",
            "intelligence_queries",
            "dependency_inventory",
        }
    finally:
        engine.dispose()


def test_review_content_hash_migration_preserves_existing_audit_history(
    tmp_path: Path, monkeypatch
) -> None:
    database_path = tmp_path / "review-history.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database_path}")
    project_root = Path(__file__).resolve().parents[2]
    config = Config(str(project_root / "alembic.ini"))
    command.upgrade(config, "0006_intelligence_foundation")
    engine = create_database_engine(f"sqlite:///{database_path}")
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO releases "
                    "(id, platform, version, metadata_json, created_at) "
                    "VALUES ('review-release', 'android', '1.0', '{}', '2026-01-01T00:00:00')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO changelog_reports "
                    "(id, release_id, previous_release_id, status, workflow_status, "
                    "markdown_content, report_json, evidence_count, created_at) VALUES "
                    "('review-report', 'review-release', NULL, 'EVIDENCE_LINKED', 'APPROVED', "
                    "'# approved', '{\"evidence_sufficient\": true}', 1, "
                    "'2026-01-01T00:00:00')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO report_workflow_events "
                    "(id, report_id, from_status, to_status, actor, note, occurred_at) VALUES "
                    "('review-event', 'review-report', 'PENDING_REVIEW', 'APPROVED', "
                    "'reviewer-label', 'approved after source check', '2026-01-01T00:01:00')"
                )
            )

        command.upgrade(config, "head")
        with engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT report_id, from_status, to_status, actor, note, content_sha256 "
                    "FROM report_workflow_events WHERE id = 'review-event'"
                )
            ).one()
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
        assert tuple(row) == (
            "review-report",
            "PENDING_REVIEW",
            "APPROVED",
            "reviewer-label",
            "approved after source check",
            None,
        )
        assert revision == "0009_notification_object_refs"
    finally:
        engine.dispose()
