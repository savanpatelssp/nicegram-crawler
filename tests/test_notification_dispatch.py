from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nicegram_crawler.cli import main as cli_main
from nicegram_crawler.core.config.settings import RuntimeSettings, TelegramConfig
from nicegram_crawler.database.models import (
    ChangeEventRecord,
    ChangelogReport,
    NotificationDelivery,
    PipelineRun,
    Release,
    SecurityFinding,
    Source,
)
from nicegram_crawler.intelligence.review import ReportWorkflowService
from nicegram_crawler.notifications.dispatch import NotificationDispatcher
from nicegram_crawler.notifications.publisher import PublicationService
from nicegram_crawler.notifications.routing import Channel, ChannelRouter


class _CapturePublisher:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def publish(self, target: str, message: str, retry_policy: object) -> str:
        self.messages.append(message)
        return "fake-message-id"


class _FailingPublisher:
    def publish(self, target: str, message: str, retry_policy: object) -> str:
        raise RuntimeError("safe simulated failure")


class _SuccessfulPublisher:
    def publish(self, target: str, message: str, retry_policy: object) -> str:
        return "fake-message-id"


def _settings(**overrides: str) -> RuntimeSettings:
    targets = {
        "telegram_channel_system_logs_id": "@system_test",
        "telegram_channel_watchtower_id": "@watchtower_test",
        "telegram_channel_intelligence_id": "@intelligence_test",
        "telegram_channel_review_desk_id": "@review_test",
    }
    targets.update(overrides)
    return RuntimeSettings(_env_file=None, **targets)


def _dispatcher(
    settings: RuntimeSettings,
    *,
    publisher: PublicationService | None = None,
    dry_run: bool = True,
) -> NotificationDispatcher:
    return NotificationDispatcher(
        ChannelRouter(settings), publisher or PublicationService(), dry_run=dry_run
    )


def _objects(
    session: Session,
) -> tuple[ChangeEventRecord, ChangelogReport, PipelineRun, SecurityFinding]:
    source = Source(id="dispatch-source", name="Fixture", platform="android")
    session.add(source)
    session.flush()
    release = Release(id="dispatch-release", platform="android", version="1.2.3")
    session.add(release)
    session.flush()
    event = ChangeEventRecord(
        id="dispatch-event",
        dedupe_key="e" * 64,
        source_id=source.id,
        platform="android",
        category="ANDROID_RELEASE_DETECTED",
        detected_at=datetime.now(UTC),
        evidence_refs=["evidence:abc123"],
    )
    report = ChangelogReport(
        id="dispatch-report",
        release_id=release.id,
        status="EVIDENCE_LINKED",
        workflow_status="AI_ANALYZED",
        markdown_content="# Fixture",
        report_json={"summary": "Evidence-backed summary", "evidence_sufficient": True},
        evidence_count=1,
    )
    run = PipelineRun(id="dispatch-run", status="RUNNING", summary_json={})
    finding = SecurityFinding(
        id="dispatch-finding",
        fingerprint="f" * 64,
        release_id=release.id,
        platform="android",
        category="DEPENDENCY_ADVISORY",
        severity="HIGH",
        status="ADVISORY",
        affected_component="crates.io:tokio@1.0.0",
        advisory_id="GHSA-1234",
        advisory_url="https://osv.dev/vulnerability/GHSA-1234?token=private",
        confidence="POSSIBLE",
        explanation=(
            "Possible exposure; dependency reachability is unknown. "
            "api_key=FAKE_OPENAI_KEY_1234567890 "
            "fake_bot_token=123456:abcdefghijklmnopqrstuvwxyz123456"
        ),
        recommendation="Review the upstream advisory.",
        evidence_refs=["https://example.test/lockfile?key=private"],
    )
    session.add_all([event, report, run, finding])
    session.commit()
    return event, report, run, finding


def test_dispatch_routes_each_internal_event_to_its_designated_channel(session: Session) -> None:
    event, report, run, finding = _objects(session)
    settings = _settings()
    capture = _CapturePublisher()
    publisher = PublicationService(dry_run_publisher=capture)
    dispatcher = _dispatcher(settings, publisher=publisher)

    system_result = dispatcher.send(
        session,
        channel=Channel.SYSTEM_LOGS,
        title="Pipeline started",
        body="Run started.",
        notification_key="pipeline_started",
        pipeline_run_id=run.id,
    )
    intelligence_result = dispatcher.send(
        session,
        channel=Channel.INTELLIGENCE,
        title="Release detected",
        body="Release evidence recorded.",
        notification_key="release_detected",
        event_id=event.id,
        evidence_refs=("evidence:abc123",),
    )
    review_result = dispatcher.send(
        session,
        channel=Channel.REVIEW_DESK,
        title="Report generated",
        body="Evidence summary available.",
        notification_key="report_generated",
        report_id=report.id,
    )
    watchtower_result = dispatcher.security_finding(session, finding)

    routed_channels = [
        result[0].channel for result in (system_result, intelligence_result, review_result)
    ]
    assert routed_channels == ["system_logs", "intelligence", "review_desk"]
    assert watchtower_result[0].channel == "watchtower"
    deliveries = list(session.scalars(select(NotificationDelivery)).all())
    assert {row.channel for row in deliveries} == {
        "system_logs",
        "intelligence",
        "review_desk",
        "watchtower",
    }
    assert all(row.status == "DRY_RUN" for row in deliveries)
    assert {row.pipeline_run_id for row in deliveries if row.channel == "system_logs"} == {
        run.id
    }
    assert {row.security_finding_id for row in deliveries if row.channel == "watchtower"} == {
        finding.id
    }
    assert all("Evidence-driven Release Intelligence" in message for message in capture.messages)
    assert all(
        message.count("Evidence-driven Release Intelligence") == 1
        for message in capture.messages
    )


def test_security_finding_message_includes_advisory_and_redacts_secrets(session: Session) -> None:
    _, _, _, finding = _objects(session)
    capture = _CapturePublisher()
    dispatcher = _dispatcher(_settings(), publisher=PublicationService(dry_run_publisher=capture))

    result = dispatcher.security_finding(session, finding)

    assert result[0].status == "DRY_RUN"
    message = capture.messages[0]
    assert "crates.io:tokio" in message
    assert "Affected version: 1.0.0" in message
    assert "GHSA-1234" in message
    assert "HIGH" in message
    assert "reachability is unknown" in message
    assert "?token=" not in message
    assert "?key=" not in message
    assert "FAKE_OPENAI_KEY" not in message
    assert "abcdefghijklmnopqrstuvwxyz123456" not in message


def test_missing_channel_configuration_is_safe_and_creates_no_delivery(session: Session) -> None:
    event, _, _, _ = _objects(session)
    dispatcher = _dispatcher(_settings(telegram_channel_intelligence_id=""))

    result = dispatcher.send(
        session,
        channel=Channel.INTELLIGENCE,
        title="Release detected",
        body="Evidence recorded.",
        notification_key="release_detected",
        event_id=event.id,
    )

    assert result == ()
    assert session.scalar(select(func.count()).select_from(NotificationDelivery)) == 0


def test_internal_notifications_default_to_dry_run_and_cannot_use_changelog(
    session: Session,
) -> None:
    event, _, _, _ = _objects(session)
    settings = _settings()
    dispatcher = NotificationDispatcher.from_settings(settings, TelegramConfig())

    dry_run = dispatcher.send(
        session,
        channel=Channel.SYSTEM_LOGS,
        title="Pipeline completed",
        body="Run completed.",
        notification_key="pipeline_succeeded",
        pipeline_run_id="dispatch-run",
    )
    rejected = dispatcher.send(
        session,
        channel=Channel.CHANGELOG,
        title="Unapproved draft",
        body="Must never publish.",
        notification_key="draft",
        event_id=event.id,
    )

    assert dry_run[0].status == "DRY_RUN"
    assert rejected == ()
    rows = list(session.scalars(select(NotificationDelivery)).all())
    assert len(rows) == 1
    assert rows[0].channel == "system_logs"


def test_failed_internal_delivery_is_isolated_and_retry_reuses_delivery_row(
    session: Session,
) -> None:
    _, _, run, _ = _objects(session)
    service = PublicationService(live_publisher=_FailingPublisher())
    dispatcher = _dispatcher(_settings(), publisher=service, dry_run=False)

    failed = dispatcher.send(
        session,
        channel=Channel.SYSTEM_LOGS,
        title="Pipeline job failed",
        body="Retry scheduled.",
        notification_key="job_failure",
        pipeline_run_id=run.id,
    )
    assert failed == ()
    failed_row = session.scalar(select(NotificationDelivery))
    assert failed_row is not None and failed_row.status == "FAILED"
    failed_id = failed_row.id
    row_count = session.scalar(select(func.count()).select_from(NotificationDelivery))
    service.live_publisher = _SuccessfulPublisher()
    retried = dispatcher.send(
        session,
        channel=Channel.SYSTEM_LOGS,
        title="Pipeline job failed",
        body="Retry scheduled.",
        notification_key="job_failure",
        pipeline_run_id=run.id,
    )
    duplicate = dispatcher.send(
        session,
        channel=Channel.SYSTEM_LOGS,
        title="Pipeline job failed",
        body="Retry scheduled.",
        notification_key="job_failure",
        pipeline_run_id=run.id,
    )

    assert retried[0].status == "DELIVERED"
    assert retried[0].delivery_id == failed_id
    assert duplicate[0].duplicate
    assert session.scalar(select(func.count()).select_from(NotificationDelivery)) == row_count


def test_review_decision_notification_stays_in_review_desk(session: Session, monkeypatch) -> None:
    _, report, _, _ = _objects(session)
    workflow = ReportWorkflowService()
    workflow.submit_for_review(session, report.id, actor="operator")
    workflow.reject(session, report.id, reviewer="reviewer", reason="Needs more evidence.")
    session.commit()
    dispatcher = _dispatcher(_settings())
    monkeypatch.setattr(cli_main, "_internal_notification_dispatcher", lambda: dispatcher)

    cli_main._notify_review_decision(
        session,
        report,
        outcome="REJECTED",
        actor="reviewer",
        reason="Needs more evidence.",
    )

    delivery = session.scalar(select(NotificationDelivery))
    assert delivery is not None
    assert delivery.report_id == report.id
    assert delivery.channel == "review_desk"
    assert delivery.status == "DRY_RUN"
