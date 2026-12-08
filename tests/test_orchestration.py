"""Durable automatic-pipeline tests; all network and database state is local to the test."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from nicegram_crawler.database.models import (
    AIAnalysis,
    Base,
    ChangeEventRecord,
    ChangelogReport,
    EvidenceRecord,
    NotificationDelivery,
    PipelineJob,
    PipelineRun,
    Release,
    ReleaseDNAProfile,
    Source,
)
from nicegram_crawler.database.models.entities import utc_now
from nicegram_crawler.database.session import create_database_engine, create_session_factory
from nicegram_crawler.intelligence.evidence import provider_json_schema
from nicegram_crawler.intelligence.providers.base import ProviderResponse, TokenUsage
from nicegram_crawler.monitoring import CrawlRunResult
from nicegram_crawler.orchestration import (
    EVENT_ANALYSIS,
    RELEASE_REPORT,
    AutomaticReleasePipeline,
    _add_release_limitations,
    _enqueue_job,
    _enqueue_recent_event_jobs,
    _enqueue_release_event_jobs,
    _ensure_release_event,
    _normalize_sha256,
    _release_analysis_ready,
    _release_event_id,
    _start_pipeline_run,
    pipeline_status,
)


def test_pipeline_jobs_are_idempotent_and_persisted(session) -> None:
    source = Source(id="fixture", name="Fixture", platform="android")
    session.add(source)
    session.flush()
    event = ChangeEventRecord(
        id="event-1",
        dedupe_key="d" * 64,
        source_id="fixture",
        platform="android",
        category="SOURCE_CHANGED",
        detected_at=utc_now(),
    )
    session.add(event)
    session.flush()

    assert _enqueue_job(
        session, job_key="event-analysis:event-1", kind=EVENT_ANALYSIS, event_id=event.id
    )
    assert not _enqueue_job(
        session, job_key="event-analysis:event-1", kind=EVENT_ANALYSIS, event_id=event.id
    )
    session.commit()

    jobs = list(session.scalars(select(PipelineJob)).all())
    assert len(jobs) == 1
    assert jobs[0].status == "PENDING"
    assert jobs[0].attempt_count == 0


@pytest.mark.parametrize("malformed", ["../outside", "g" * 64, "a" * 63, ""])
def test_artifact_digests_cannot_escape_the_cache(malformed: str) -> None:
    assert _normalize_sha256(malformed) is None
    assert _normalize_sha256("sha256:" + "A" * 64) == "a" * 64


def test_recent_jobs_include_non_android_source_changes(session) -> None:
    session.add(Source(id="website", name="Homepage", platform="website"))
    session.flush()
    event = ChangeEventRecord(
        id="website-event",
        dedupe_key="w" * 64,
        source_id="website",
        platform="website",
        category="SOURCE_CHANGED",
        detected_at=utc_now(),
    )
    session.add(event)
    session.flush()

    assert _enqueue_recent_event_jobs(session, utc_now() - timedelta(minutes=1)) == 1
    assert session.scalar(select(PipelineJob).where(PipelineJob.event_id == event.id)) is not None


def test_stale_pipeline_run_is_recovered_and_replayed(session) -> None:
    session.add(Source(id="android", name="Android", platform="android"))
    session.flush()
    release = Release(
        id="restart-release", platform="android", version="1.0", source_id="android"
    )
    session.add(release)
    session.flush()
    stale_job = PipelineJob(
        job_key="release-report:restart-release",
        kind=RELEASE_REPORT,
        release_id=release.id,
        status="RUNNING",
        attempt_count=2,
        available_at=utc_now(),
        lease_expires_at=utc_now() + timedelta(minutes=10),
    )
    session.add(stale_job)
    session.flush()
    first_id = "run-first"
    initial_cutoff = _start_pipeline_run(session, first_id)
    first = session.get(PipelineRun, first_id)
    assert first is not None
    first.started_at = datetime.now(UTC) - timedelta(hours=2)
    session.commit()

    replay_cutoff = _start_pipeline_run(session, "run-replay")
    first = session.get(PipelineRun, first_id)
    replay = session.get(PipelineRun, "run-replay")
    assert first is not None and replay is not None
    assert first.status == "FAILED"
    assert "replayed" in (first.error_summary or "")
    assert replay.status == "RUNNING"
    assert replay_cutoff <= initial_cutoff
    assert stale_job.status == "PENDING"
    assert stale_job.attempt_count == 2
    assert stale_job.lease_expires_at is None


def test_release_event_and_limitations_are_deterministic(session) -> None:
    source = Source(
        id="android", name="Android", platform="android", collector_type="github_repository"
    )
    previous = Release(
        id="previous",
        platform="android",
        version="1.0",
        source_id="android",
        artifact_sha256="a" * 64,
    )
    current = Release(
        id="current",
        platform="android",
        version="1.1",
        source_id="android",
        source_url="https://github.com/example/app/releases/tag/v1.1",
        artifact_url="https://github.com/example/app/releases/download/v1.1/app.apk",
        artifact_sha256="b" * 64,
        artifact_size=4096,
    )
    session.add(source)
    session.flush()
    session.add_all([previous, current])
    session.flush()

    event = _ensure_release_event(session, current, previous, ())
    assert event.id == _release_event_id(current.id)
    limitation = "APK metadata is not an independent verification."
    _add_release_limitations(session, current, [limitation])
    _add_release_limitations(session, current, [limitation])
    session.commit()

    records = list(
        session.scalars(select(EvidenceRecord).where(EvidenceRecord.event_id == event.id)).all()
    )
    assert {record.evidence_type for record in records} == {
        "github_release_metadata",
        "artifact_metadata",
        "analysis_limitation",
    }
    assert sum(record.evidence_type == "analysis_limitation" for record in records) == 1
    assert len(event.evidence_refs) == len(records)


def test_release_jobs_cover_only_events_between_release_dates(session) -> None:
    source = Source(id="android", name="Android", platform="android")
    session.add(source)
    session.flush()
    previous_at = datetime(2026, 1, 1, tzinfo=UTC)
    current_at = datetime(2026, 2, 1, tzinfo=UTC)
    previous = Release(
        id="previous-range",
        platform="android",
        version="1.0",
        source_id="android",
        released_at=previous_at,
    )
    current = Release(
        id="current-range",
        platform="android",
        version="1.1",
        source_id="android",
        released_at=current_at,
        created_at=datetime(2026, 1, 15, tzinfo=UTC),
    )
    session.add_all([previous, current])
    session.flush()
    session.add(
        PipelineJob(
            job_key="release-report:current-range",
            kind=RELEASE_REPORT,
            release_id="current-range",
            status="PENDING",
            attempt_count=0,
            available_at=current_at,
            created_at=datetime(2026, 2, 1, 12, tzinfo=UTC),
        )
    )
    session.flush()
    events = [
        ChangeEventRecord(
            id=event_id,
            dedupe_key=event_id.ljust(64, "x"),
            source_id="android",
            platform="android",
            category="SOURCE_CHANGED",
            detected_at=detected_at,
            created_at=created_at,
        )
        for event_id, detected_at, created_at in (
            ("old-event", previous_at - timedelta(days=1), previous_at - timedelta(days=1)),
            ("eligible-event", previous_at + timedelta(days=1), previous_at + timedelta(days=1)),
            ("future-event", current_at + timedelta(days=1), current_at + timedelta(days=1)),
        )
    ]
    session.add_all(events)
    session.flush()

    assert _enqueue_release_event_jobs(session, current) == 1
    assert not _release_analysis_ready(session, current.id)
    eligible_job = session.scalar(
        select(PipelineJob).where(PipelineJob.event_id == "eligible-event")
    )
    assert eligible_job is not None
    eligible_job.status = "SUCCEEDED"
    session.flush()
    assert _release_analysis_ready(session, current.id)


class _FixtureProvider:
    provider_id = "openai_compatible"
    model_id = "deepseek/deepseek-v4-flash-0731"

    async def generate_text(self, prompt: str, options: Any) -> ProviderResponse:
        raise AssertionError("The pipeline must request structured analysis.")

    async def generate_structured(
        self, prompt: str, schema: dict[str, object], options: Any
    ) -> ProviderResponse:
        context = json.loads(prompt)
        evidence = context["evidence"]
        reference = evidence[0]
        result = {
            "summary": "A public release record was observed.",
            "claims": [
                {
                    "claim_id": "release-record",
                    "statement": "The release record identifies the published version.",
                    "classifications": ["UNKNOWN"],
                    "confidence": "LOW",
                    "verification_status": "EVIDENCE_LINKED",
                    "explanation": "This describes release metadata only.",
                    "evidence_ids": [reference["id"]],
                    "certainty": None,
                }
            ],
            "evidence": [reference],
        }
        assert schema == provider_json_schema()
        return ProviderResponse(
            self.provider_id,
            self.model_id,
            text=json.dumps(result),
            structured_data=result,
            usage=TokenUsage(120, 50, Decimal("0.0012")),
        )


class _FixtureCrawler:
    def __init__(self, database_url: str, result: CrawlRunResult | None = None) -> None:
        self.database_url = database_url
        self.result = result or CrawlRunResult("fixture-crawl", 2, 2, 0, 0, 2)
        self.calls = 0

    async def run(self, *, force: bool = False) -> CrawlRunResult:
        self.calls += 1
        engine = create_database_engine(self.database_url)
        factory = create_session_factory(engine)
        try:
            with factory() as session:
                for source_id, platform in (("android", "android"), ("ios", "ios")):
                    if session.get(Source, source_id) is None:
                        session.add(Source(id=source_id, name=platform, platform=platform))
                session.flush()
                if session.scalar(select(Release.id).where(Release.id == "release-1")) is None:
                    session.add(
                        Release(
                            id="release-1",
                            platform="android",
                            version="1.0",
                            source_id="android",
                            source_url="https://github.com/example/app/releases/tag/v1.0",
                            metadata_json={"name": "Nicegram 1.0"},
                        )
                    )
                if session.scalar(select(Release.id).where(Release.id == "release-ios-1")) is None:
                    session.add(
                        Release(
                            id="release-ios-1",
                            platform="ios",
                            version="8.0",
                            source_id="ios",
                            source_url="https://apps.apple.com/app/nicegram/id1608870673",
                            metadata_json={"bundle_id": "me.nicegram"},
                        )
                    )
                session.commit()
        finally:
            engine.dispose()
        return self.result


def _write_config(config_dir: Path, database_url: str) -> None:
    config_dir.mkdir()
    (config_dir / "crawler.yml").write_text(
        "project: {name: Nicegram Crawler, owner: SP NET INC}\n"
        f"storage: {{snapshot_dir: {config_dir / 'snapshots'}, database_url: {database_url}}}\n"
        "logging: {level: INFO, format: json}\n"
        "monitoring: {enabled: true, platform: android}\n",
        encoding="utf-8",
    )
    (config_dir / "sources.yml").write_text("sources: []\n", encoding="utf-8")
    (config_dir / "ai.yml").write_text(
        "provider: openai_compatible\n"
        "model: deepseek/deepseek-v4-flash-0731\n"
        "base_url: https://openrouter.ai/api/v1\n"
        "request_timeout_seconds: 5\nmax_retries: 0\n"
        "analysis: {require_evidence_for_confirmed_claims: true, "
        "allow_unverified_changelog_claims: false}\n",
        encoding="utf-8",
    )
    (config_dir / "telegram.yml").write_text("mode: DRY_RUN\n", encoding="utf-8")


def test_automatic_provider_refuses_a_different_model(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    _write_config(config_dir, f"sqlite:///{tmp_path / 'provider.sqlite3'}")
    ai_path = config_dir / "ai.yml"
    ai_path.write_text(
        ai_path.read_text(encoding="utf-8").replace(
            "deepseek/deepseek-v4-flash-0731", "some/other-model"
        ),
        encoding="utf-8",
    )

    provider, _, error = AutomaticReleasePipeline(config_dir)._configured_provider()

    assert provider is None
    assert error is not None
    assert "deepseek/deepseek-v4-flash-0731" in error
    assert "fallback" in error


def test_pipeline_routes_events_and_creates_four_views_in_dry_run(
    tmp_path: Path, monkeypatch
) -> None:
    database_path = tmp_path / "pipeline.sqlite3"
    database_url = f"sqlite:///{database_path}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("TELEGRAM_CHANNEL_REVIEW_DESK_ID", "@fixture_review")
    monkeypatch.setenv("TELEGRAM_CHANNEL_SYSTEM_LOGS_ID", "@fixture_system_logs")
    monkeypatch.setenv("TELEGRAM_CHANNEL_WATCHTOWER_ID", "@fixture_watchtower")
    monkeypatch.setenv("TELEGRAM_CHANNEL_INTELLIGENCE_ID", "@fixture_intelligence")
    monkeypatch.delenv("TELEGRAM_CHANNEL_CRAWLER_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_CHANNEL_CHANGELOG_ID", raising=False)
    config_dir = tmp_path / "config"
    _write_config(config_dir, database_url)

    engine = create_database_engine(database_url)
    Base.metadata.create_all(engine)
    engine.dispose()

    crawler = _FixtureCrawler(database_url)
    pipeline = AutomaticReleasePipeline(
        config_dir,
        crawler=crawler,
        provider=_FixtureProvider(),
        run_apk_tools=False,
    )
    result = asyncio.run(pipeline.run_once())
    assert result.status == "SUCCEEDED"
    assert result.reports_created == 2

    engine = create_database_engine(database_url)
    factory = create_session_factory(engine)
    try:
        with factory() as session:
            reports = list(session.scalars(select(ChangelogReport)).all())
            assert len(reports) == 2
            assert all(report.workflow_status == "PENDING_REVIEW" for report in reports)
            assert all(report.report_json["evidence_sufficient"] for report in reports)
            headings = {
                report.report_json["platform"]: report.markdown_content.splitlines()[0]
                for report in reports
            }
            assert headings == {"android": "# Nicegram Android 1.0", "ios": "# Nicegram iOS 8.0"}
            for report in reports:
                for view in ("user-friendly", "technical", "security", "developer"):
                    assert report.report_json["reports"][f"{view.replace('-', '_')}_markdown"]
            deliveries = list(session.scalars(select(NotificationDelivery)).all())
            assert sum(delivery.channel == "review_desk" for delivery in deliveries) == 4
            assert {delivery.channel for delivery in deliveries} >= {
                "system_logs",
                "intelligence",
                "review_desk",
            }
            assert {delivery.target for delivery in deliveries} <= {
                "@fixture_review",
                "@fixture_system_logs",
                "@fixture_watchtower",
                "@fixture_intelligence",
            }
            assert all(delivery.status == "DRY_RUN" for delivery in deliveries)
            first_intelligence_deliveries = sum(
                delivery.channel == "intelligence" for delivery in deliveries
            )
            analyses = list(session.scalars(select(AIAnalysis)).all())
            assert len(analyses) == 2
            analyzed_event_ids = {analysis.event_id for analysis in analyses}
            intelligence_event_deliveries = [
                delivery
                for delivery in deliveries
                if delivery.channel == "intelligence"
                and delivery.event_id in analyzed_event_ids
            ]
            assert len(intelligence_event_deliveries) >= 2 * len(analyzed_event_ids)
            assert sum(
                delivery.pipeline_run_id == result.run_id for delivery in deliveries
            ) >= 5
            assert all(analysis.cost_usd == Decimal("0.0012000000") for analysis in analyses)
            assert session.scalar(select(func.count()).select_from(ReleaseDNAProfile)) == 2
            assert not session.scalar(
                select(func.count()).select_from(PipelineJob).where(PipelineJob.status == "FAILED")
            )
    finally:
        engine.dispose()

    second = asyncio.run(pipeline.run_once())
    assert second.reports_created == 0
    assert crawler.calls == 2

    engine = create_database_engine(database_url)
    factory = create_session_factory(engine)
    try:
        with factory() as session:
            deliveries = list(session.scalars(select(NotificationDelivery)).all())
            assert sum(delivery.channel == "review_desk" for delivery in deliveries) == 4
            assert sum(delivery.channel == "intelligence" for delivery in deliveries) == (
                first_intelligence_deliveries
            )
    finally:
        engine.dispose()

    status = pipeline_status(database_url)
    assert status["prompt_tokens"] == 240
    assert status["completion_tokens"] == 100
    assert status["cost_usd"] == Decimal("0.0024000000")


def test_partial_crawl_records_system_lifecycle_notifications(
    tmp_path: Path, monkeypatch
) -> None:
    database_url = f"sqlite:///{tmp_path / 'partial.sqlite3'}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("TELEGRAM_CHANNEL_SYSTEM_LOGS_ID", "@fixture_system_logs")
    monkeypatch.setenv("TELEGRAM_CHANNEL_REVIEW_DESK_ID", "@fixture_review")
    config_dir = tmp_path / "config"
    _write_config(config_dir, database_url)
    engine = create_database_engine(database_url)
    Base.metadata.create_all(engine)
    engine.dispose()

    crawler = _FixtureCrawler(database_url, CrawlRunResult("partial-crawl", 2, 1, 1, 1, 1))
    pipeline = AutomaticReleasePipeline(
        config_dir,
        crawler=crawler,
        provider=_FixtureProvider(),
        run_apk_tools=False,
    )
    result = asyncio.run(pipeline.run_once())

    assert result.status == "PARTIAL"
    engine = create_database_engine(database_url)
    factory = create_session_factory(engine)
    try:
        with factory() as session:
            run = session.get(PipelineRun, result.run_id)
            assert run is not None and run.status == "PARTIAL"
            system_deliveries = list(
                session.scalars(
                    select(NotificationDelivery).where(
                        NotificationDelivery.pipeline_run_id == result.run_id,
                        NotificationDelivery.channel == "system_logs",
                    )
                ).all()
            )
            assert len(system_deliveries) >= 5
            assert all(delivery.status == "DRY_RUN" for delivery in system_deliveries)
    finally:
        engine.dispose()


def test_pipeline_exception_is_persisted_and_notified_without_publication(
    tmp_path: Path, monkeypatch
) -> None:
    database_url = f"sqlite:///{tmp_path / 'failed.sqlite3'}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("TELEGRAM_CHANNEL_SYSTEM_LOGS_ID", "@fixture_system_logs")
    config_dir = tmp_path / "config"
    _write_config(config_dir, database_url)
    engine = create_database_engine(database_url)
    Base.metadata.create_all(engine)
    engine.dispose()

    def fail_release_query(*_: Any) -> list[Release]:
        raise RuntimeError("simulated cycle failure")

    monkeypatch.setattr("nicegram_crawler.orchestration._new_releases", fail_release_query)
    pipeline = AutomaticReleasePipeline(
        config_dir,
        crawler=_FixtureCrawler(database_url),
        provider=_FixtureProvider(),
        run_apk_tools=False,
    )
    with pytest.raises(RuntimeError, match="simulated cycle failure"):
        asyncio.run(pipeline.run_once())

    engine = create_database_engine(database_url)
    factory = create_session_factory(engine)
    try:
        with factory() as session:
            run = session.scalar(select(PipelineRun).order_by(PipelineRun.started_at.desc()))
            assert run is not None and run.status == "FAILED"
            system_deliveries = list(
                session.scalars(
                    select(NotificationDelivery).where(
                        NotificationDelivery.pipeline_run_id == run.id,
                        NotificationDelivery.channel == "system_logs",
                    )
                ).all()
            )
            assert len(system_deliveries) == 3
            assert all(delivery.status == "DRY_RUN" for delivery in system_deliveries)
            assert not session.scalar(
                select(func.count())
                .select_from(NotificationDelivery)
                .where(NotificationDelivery.channel == "changelog")
            )
    finally:
        engine.dispose()
