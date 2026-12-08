from datetime import UTC, datetime
from hashlib import sha256
from html.parser import HTMLParser

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nicegram_crawler.core.config.settings import RuntimeSettings
from nicegram_crawler.core.exceptions import NotificationError
from nicegram_crawler.database.models import (
    ChangeEventRecord,
    ChangelogReport,
    NotificationDelivery,
    Release,
    ReportWorkflowEvent,
    Source,
)
from nicegram_crawler.intelligence.review import ReportWorkflowService
from nicegram_crawler.notifications.formatter import (
    blockquote,
    bold,
    code_block,
    format_channel_message,
    format_message,
    format_rich_messages,
    hyperlink,
    inline_code,
    italic,
    spoiler,
    strikethrough,
    text,
    underline,
)
from nicegram_crawler.notifications.publisher import (
    PublicationService,
    RetryPolicy,
    TelegramPublisher,
)
from nicegram_crawler.notifications.routing import Channel, ChannelRouter


def _approve_report(session: Session, report: ChangelogReport) -> None:
    workflow = ReportWorkflowService()
    workflow.generated(session, report)
    workflow.submit_for_review(session, report.id, actor="operator")
    workflow.approve(session, report.id, reviewer="reviewer", reason="Evidence checked.")


def test_formatter_escapes_text_validates_links_and_respects_length() -> None:
    message = format_message(
        "<Update>",
        "Added & improved",
        source_url="https://example.test/release",
        hashtags=("#Android!",),
    )
    assert "&lt;Update&gt;" in message
    assert "Added &amp; improved" in message
    assert "#Android" in message
    assert '<a href="https://example.test/release">Source</a>' in message
    truncated = format_message("Title", "long " * 500, max_length=400)
    assert len(truncated) <= 400
    with pytest.raises(NotificationError, match="HTTP"):
        format_message("Title", "body", source_url="javascript:alert(1)")


def test_rich_formatter_supports_safe_html_and_splits_valid_messages() -> None:
    nodes = [
        bold(text("bold & <script>")),
        italic(text(" italic")),
        underline(text(" underline")),
        strikethrough(text(" removed")),
        inline_code(text("x < y & z")),
        code_block(text("print('<safe>')\n")),
        hyperlink("https://example.test/?q=a&b=c", text("link")),
        blockquote(text("quoted text")),
        spoiler(text("hidden")),
        text(" long & safe " * 80),
    ]
    messages = format_rich_messages("Rich <title>", nodes, max_length=320)
    assert len(messages) > 1
    assert all(len(message) <= 320 for message in messages)
    assert "&lt;script&gt;" in "".join(messages)
    assert "<script>" not in "".join(messages)
    assert "<tg-spoiler>" in "".join(messages)

    class MarkupValidator(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=False)
            self.stack: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            self.stack.append(tag)
            if tag == "a":
                href = dict(attrs).get("href", "")
                assert isinstance(href, str) and href.startswith("https://")

        def handle_endtag(self, tag: str) -> None:
            assert self.stack.pop() == tag

    for message in messages:
        validator = MarkupValidator()
        validator.feed(message)
        validator.close()
        assert validator.stack == []


def test_rich_formatter_rejects_unsafe_links_and_escapes_ai_html() -> None:
    with pytest.raises(NotificationError, match="HTTP or HTTPS"):
        hyperlink("javascript:alert(1)", text("unsafe"))
    with pytest.raises(NotificationError, match="HTTP or HTTPS"):
        format_rich_messages("title", "safe", source_url="data:text/html,unsafe")
    message = format_rich_messages("title", "<b>model output</b>", include_footer=False)[0]
    assert message.endswith("&lt;b&gt;model output&lt;/b&gt;")
    assert "<b>model output</b>" not in message


@pytest.mark.parametrize(
    "url",
    (
        "https://example.test/path with space",
        "https://[broken-ipv6",
        "https://example.test:99999/path",
        "https://example.test\\@attacker.test/path",
    ),
)
def test_rich_formatter_rejects_malformed_or_ambiguous_links(url: str) -> None:
    with pytest.raises(NotificationError, match="HTTP or HTTPS"):
        hyperlink(url, text("unsafe"))


@pytest.mark.parametrize(
    ("channel", "icon", "label"),
    (
        (Channel.CHANGELOG, "📣", "RELEASE UPDATE"),
        (Channel.SYSTEM_LOGS, "⚙️", "SYSTEM STATUS"),
        (Channel.WATCHTOWER, "🚨", "ALERT"),
        (Channel.INTELLIGENCE, "🔬", "INVESTIGATION"),
        (Channel.REVIEW_DESK, "📝", "PENDING REVIEW"),
    ),
)
def test_channel_templates_use_consistent_channel_headings(
    channel: Channel, icon: str, label: str
) -> None:
    messages = format_channel_message(
        channel,
        "APK investigation",
        "Manifest metadata changed.",
        evidence_refs=("evidence:1",),
        confidence="HIGH",
        status="PENDING_REVIEW" if channel is Channel.REVIEW_DESK else "WARNING",
        occurred_at=datetime(2026, 1, 2, 3, 4, tzinfo=UTC),
    )
    rendered = "\n".join(messages)
    assert messages[0].startswith(f"<b>{icon} {label}</b>")
    assert rendered.count(icon) == 1
    assert "2026-01-02 03:04 UTC" in rendered
    assert "APK investigation" in rendered
    assert "Manifest metadata changed." in rendered
    assert "evidence:1" in rendered
    if channel is Channel.REVIEW_DESK:
        assert "PENDING_REVIEW" not in rendered
    else:
        assert "WARNING" in rendered
    assert "NICEGRAM-CRAWLER" not in rendered


@pytest.mark.parametrize("channel", tuple(Channel))
def test_channel_footer_appears_exactly_once(channel: Channel) -> None:
    messages = format_channel_message(
        channel,
        "Compact status",
        "Current source state. " * 500,
        occurred_at=datetime(2026, 1, 2, 3, 4, tzinfo=UTC),
    )
    rendered = "".join(messages)
    assert len(messages) > 1
    assert all(len(message) <= 4096 for message in messages)
    assert rendered.count("Evidence-driven Release Intelligence") == 1
    assert rendered.count("Powered by SP NET INC.") == 1
    assert rendered.count("Independent project · Not affiliated with Nicegram") == 1


def test_dry_run_delivery_is_idempotent_and_live_send_is_disabled(session: Session) -> None:
    session.add(Source(id="android", name="Android", platform="android"))
    session.commit()
    session.add(
        ChangeEventRecord(
            id="event-1",
            dedupe_key="d" * 64,
            source_id="android",
            platform="android",
            category="release",
            detected_at=datetime.now(UTC),
            status="VERIFIED",
        )
    )
    session.commit()
    service = PublicationService()
    first = service.publish_once(session, event_id="event-1", target="@test", message="preview")
    duplicate = service.publish_once(
        session, event_id="event-1", target="@test", message="preview"
    )
    assert first.status == "DRY_RUN"
    assert not first.duplicate and duplicate.duplicate
    delivery = session.scalar(select(NotificationDelivery))
    assert delivery is not None and delivery.delivered_at is None
    with pytest.raises(NotificationError, match="disabled"):
        service.publish_once(
            session, event_id="event-1", target="@test", message="preview", dry_run=False
        )


def test_named_channel_recognizes_a_legacy_delivery_for_the_same_target(session: Session) -> None:
    session.add(Source(id="android", name="Android", platform="android"))
    session.commit()
    session.add(
        ChangeEventRecord(
            id="legacy-event",
            dedupe_key="l" * 64,
            source_id="android",
            platform="android",
            category="change",
            detected_at=datetime.now(UTC),
            status="VERIFIED",
        )
    )
    session.commit()
    target = "@same_destination"
    object_ref = "event:legacy-event"
    legacy_key = sha256(f"telegram\0{target}\0{object_ref}".encode()).hexdigest()
    session.add(
        NotificationDelivery(
            event_id="legacy-event",
            channel="telegram",
            target=target,
            idempotency_key=legacy_key,
            status="DELIVERED",
            attempt_count=1,
            content_sha256=sha256(b"already sent").hexdigest(),
            external_message_id="77",
            delivered_at=datetime.now(UTC),
        )
    )
    session.commit()

    result = PublicationService().publish_once(
        session,
        event_id="legacy-event",
        channel=Channel.WATCHTOWER.value,
        target=target,
        message="already sent",
    )

    rows = list(
        session.scalars(
            select(NotificationDelivery).where(NotificationDelivery.event_id == "legacy-event")
        ).all()
    )
    assert result.duplicate
    assert result.delivery_id == rows[0].id
    assert result.external_message_id == "77"
    assert len(rows) == 1


def test_retry_policy_is_bounded() -> None:
    assert RetryPolicy(max_attempts=4, initial_delay_seconds=2, max_delay_seconds=10)
    with pytest.raises(ValueError, match="max_attempts"):
        RetryPolicy(max_attempts=11)


def test_live_telegram_delivery_uses_central_publisher_and_deduplicates(session: Session) -> None:
    import httpx

    session.add(Source(id="android", name="Android", platform="android"))
    session.commit()
    session.add(
        ChangeEventRecord(
            id="live-event",
            dedupe_key="e" * 64,
            source_id="android",
            platform="android",
            category="change",
            detected_at=datetime.now(UTC),
            status="VERIFIED",
        )
    )
    session.commit()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                429,
                json={"ok": False, "error_code": 429, "parameters": {"retry_after": 0}},
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    bot = TelegramPublisher("token-fixture", client=client)
    service = PublicationService(live_publisher=bot, retry_policy=RetryPolicy(max_attempts=2))
    first = service.publish_once(
        session,
        event_id="live-event",
        target="@channel",
        message="<b>safe</b>",
        dry_run=False,
        confirmed=True,
    )
    duplicate = service.publish_once(
        session,
        event_id="live-event",
        target="@channel",
        message="<b>safe</b>",
        dry_run=False,
        confirmed=True,
    )
    client.close()
    assert first.status == "DELIVERED"
    assert first.attempt_count == 2
    assert first.external_message_id == "42"
    assert duplicate.duplicate
    assert calls == 2


def test_dry_run_can_upgrade_to_live_without_a_second_delivery_record(session: Session) -> None:
    import httpx

    session.add(Source(id="android", name="Android", platform="android"))
    session.commit()
    session.add(
        ChangeEventRecord(
            id="upgrade-event",
            dedupe_key="u" * 64,
            source_id="android",
            platform="android",
            category="change",
            detected_at=datetime.now(UTC),
            status="DETECTED",
        )
    )
    session.commit()

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 88}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    service = PublicationService(live_publisher=TelegramPublisher("fixture-token", client=client))
    dry = service.publish_once(
        session,
        event_id="upgrade-event",
        channel=Channel.WATCHTOWER.value,
        target="@watchtower_test",
        message="preview",
    )
    live = service.publish_once(
        session,
        event_id="upgrade-event",
        channel=Channel.WATCHTOWER.value,
        target="@watchtower_test",
        message="preview",
        dry_run=False,
        confirmed=True,
    )
    client.close()
    rows = list(
        session.scalars(
            select(NotificationDelivery).where(NotificationDelivery.event_id == "upgrade-event")
        ).all()
    )
    assert dry.status == "DRY_RUN"
    assert live.status == "DELIVERED" and not live.duplicate
    assert live.external_message_id == "88"
    assert len(rows) == 1
    assert rows[0].attempt_count == 1


def test_failed_delivery_is_recorded_and_retried_on_the_same_row(session: Session) -> None:
    session.add(Source(id="android", name="Android", platform="android"))
    session.commit()
    session.add(
        ChangeEventRecord(
            id="retry-event",
            dedupe_key="r" * 64,
            source_id="android",
            platform="android",
            category="change",
            detected_at=datetime.now(UTC),
            status="DETECTED",
        )
    )
    session.commit()

    class FailThenSucceed:
        last_attempt_count = 0
        fail = True

        def publish(self, target: str, message: str, retry_policy: RetryPolicy) -> str:
            self.last_attempt_count = 2 if self.fail else 1
            if self.fail:
                self.fail = False
                raise NotificationError("fixture token must not reach delivery logs")
            return "101"

    publisher = FailThenSucceed()
    service = PublicationService(live_publisher=publisher)
    with pytest.raises(NotificationError, match="Telegram delivery failed"):
        service.publish_once(
            session,
            event_id="retry-event",
            channel=Channel.INTELLIGENCE.value,
            target="@intelligence_test",
            message="technical finding",
            dry_run=False,
            confirmed=True,
        )
    failed = session.scalar(
        select(NotificationDelivery).where(NotificationDelivery.event_id == "retry-event")
    )
    assert failed is not None and failed.status == "FAILED"
    assert failed.attempt_count == 2
    assert "fixture token" not in (failed.error_summary or "")

    delivered = service.publish_once(
        session,
        event_id="retry-event",
        channel=Channel.INTELLIGENCE.value,
        target="@intelligence_test",
        message="technical finding",
        dry_run=False,
        confirmed=True,
    )
    rows = list(
        session.scalars(
            select(NotificationDelivery).where(NotificationDelivery.event_id == "retry-event")
        ).all()
    )
    assert delivered.status == "DELIVERED"
    assert delivered.delivery_id == failed.id
    assert len(rows) == 1 and rows[0].attempt_count == 3


def test_get_chat_checks_a_channel_without_sending_a_message() -> None:
    import httpx

    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.url.path.rsplit("/", 1)[-1])
        assert request.url.path.endswith("/getChat")
        return httpx.Response(200, json={"ok": True, "result": {"type": "channel"}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = TelegramPublisher("fixture-token", client=client).get_chat("@channel_test")
    client.close()
    assert result["type"] == "channel"
    assert methods == ["getChat"]


def test_get_chat_member_checks_post_permission_without_sending() -> None:
    import httpx

    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.url.path.rsplit("/", 1)[-1])
        assert request.url.path.endswith("/getChatMember")
        assert request.read().decode().endswith('"user_id":42}')
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {"status": "administrator", "can_post_messages": True},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = TelegramPublisher("fixture-token", client=client).get_chat_member(
        "@channel_test", 42
    )
    client.close()
    assert result["status"] == "administrator"
    assert result["can_post_messages"] is True
    assert methods == ["getChatMember"]


def test_report_dry_run_delivery_is_idempotent(session: Session) -> None:
    release = Release(platform="android", version="3.0")
    session.add(release)
    session.commit()
    report = ChangelogReport(
        release_id=release.id,
        status="EVIDENCE_LINKED",
        workflow_status="DRAFT",
        markdown_content="# Nicegram 3.0",
        report_json={"evidence_sufficient": True},
        evidence_count=1,
    )
    session.add(report)
    session.flush()
    _approve_report(session, report)
    session.commit()
    service = PublicationService()
    first = service.publish_once(
        session,
        report_id=report.id,
        target="@test",
        message="preview",
    )
    duplicate = service.publish_once(
        session,
        report_id=report.id,
        target="@test",
        message="preview",
    )
    delivery = session.scalar(
        select(NotificationDelivery).where(NotificationDelivery.report_id == report.id)
    )
    assert first.status == "DRY_RUN"
    assert not first.duplicate and duplicate.duplicate
    assert delivery is not None and delivery.event_id is None


def test_all_five_channels_route_explicitly_with_independent_deliveries(session: Session) -> None:
    release = Release(platform="android", version="4.0")
    session.add(release)
    session.commit()
    report = ChangelogReport(
        release_id=release.id,
        status="EVIDENCE_LINKED",
        workflow_status="DRAFT",
        markdown_content="# Nicegram 4.0",
        report_json={"evidence_sufficient": True},
        evidence_count=1,
    )
    session.add(report)
    session.flush()
    _approve_report(session, report)
    session.commit()
    settings = RuntimeSettings(
        _env_file=None,
        telegram_channel_crawler_id="@changelog_test",
        telegram_channel_system_logs_id="-1001001",
        telegram_channel_watchtower_id="@watchtower_test",
        telegram_channel_intelligence_id="-1001002",
        telegram_channel_review_desk_id="@reviewdesk_test",
    )
    router = ChannelRouter(settings)
    routes = router.resolve_many(tuple(Channel))
    service = PublicationService()
    for route in routes:
        result = service.publish_once(
            session,
            report_id=report.id,
            channel=route.channel.value,
            target=route.target,
            message=f"preview for {route.channel.value}",
        )
        assert result.status == "DRY_RUN"
        assert result.channel == route.channel.value
    deliveries = list(
        session.scalars(
            select(NotificationDelivery).where(NotificationDelivery.report_id == report.id)
        ).all()
    )
    assert {delivery.channel for delivery in deliveries} == {channel.value for channel in Channel}
    assert len({delivery.idempotency_key for delivery in deliveries}) == 5


def test_public_channel_blocks_unapproved_and_non_report_objects(session: Session) -> None:
    release = Release(platform="android", version="5.0")
    session.add(release)
    session.commit()
    report = ChangelogReport(
        release_id=release.id,
        status="EVIDENCE_LINKED",
        workflow_status="PENDING_REVIEW",
        markdown_content="# Pending",
        report_json={"evidence_sufficient": True},
        evidence_count=1,
    )
    session.add(report)
    session.commit()
    service = PublicationService()
    with pytest.raises(NotificationError, match="human-approved"):
        service.publish_once(
            session,
            report_id=report.id,
            channel=Channel.CHANGELOG.value,
            target="@changelog_test",
            message="must not publish",
        )
    with pytest.raises(NotificationError, match="Only approved release reports"):
        service.publish_once(
            session,
            event_id="untrusted-event",
            channel=Channel.CHANGELOG.value,
            target="@changelog_test",
            message="must not publish",
        )


def test_report_approval_lifecycle_is_auditable_and_separate_from_publishing(
    session: Session,
) -> None:
    release = Release(platform="android", version="6.0")
    session.add(release)
    session.commit()
    report = ChangelogReport(
        release_id=release.id,
        status="EVIDENCE_LINKED",
        workflow_status="DRAFT",
        markdown_content="# Nicegram 6.0",
        report_json={"evidence_sufficient": True},
        evidence_count=1,
    )
    session.add(report)
    session.flush()
    workflow = ReportWorkflowService()
    workflow.generated(session, report)
    session.commit()
    assert report.workflow_status == "AI_ANALYZED"
    with pytest.raises(NotificationError, match="requires PENDING_REVIEW"):
        workflow.approve(session, report.id, reviewer="reviewer", reason="Looks correct.")

    workflow.submit_for_review(session, report.id, actor="operator")
    session.commit()
    assert report.workflow_status == "PENDING_REVIEW"
    workflow.approve(session, report.id, reviewer="human-reviewer", reason="Evidence checked.")
    session.commit()
    assert report.workflow_status == "APPROVED"

    events = workflow.history(session, report.id)
    assert [(event.from_status, event.to_status) for event in events] == [
        ("DRAFT", "AI_ANALYZED"),
        ("AI_ANALYZED", "PENDING_REVIEW"),
        ("PENDING_REVIEW", "APPROVED"),
    ]
    assert events[-1].actor == "human-reviewer"
    assert events[-1].note == "Evidence checked."
    assert events[-1].content_sha256 is not None
    assert (
        session.scalar(
            select(func.count())
            .select_from(ReportWorkflowEvent)
            .where(ReportWorkflowEvent.report_id == report.id)
        )
        == 3
    )


def test_report_content_change_invalidates_review_and_public_approval(session: Session) -> None:
    release = Release(platform="android", version="8.0")
    session.add(release)
    session.commit()
    report = ChangelogReport(
        release_id=release.id,
        status="EVIDENCE_LINKED",
        workflow_status="DRAFT",
        markdown_content="# Nicegram 8.0",
        report_json={"evidence_sufficient": True},
        evidence_count=1,
    )
    session.add(report)
    session.flush()
    workflow = ReportWorkflowService()
    workflow.generated(session, report)
    workflow.submit_for_review(session, report.id, actor="operator")
    session.commit()

    report.markdown_content += "\nChanged after submission."
    session.flush()
    with pytest.raises(NotificationError, match="changed after review submission"):
        workflow.approve(session, report.id, reviewer="reviewer", reason="Checked.")
    _, resubmitted = workflow.submit_for_review(session, report.id, actor="operator")
    assert resubmitted is True
    workflow.approve(session, report.id, reviewer="reviewer", reason="Checked.")
    session.commit()
    report.markdown_content += "\nChanged after approval."
    session.flush()
    with pytest.raises(NotificationError, match="does not match the version approved"):
        PublicationService().publish_once(
            session,
            report_id=report.id,
            channel=Channel.CHANGELOG.value,
            target="@changelog_test",
            message="public report",
        )


def test_rejected_or_insufficient_reports_cannot_be_approved_or_published(
    session: Session,
) -> None:
    release = Release(platform="android", version="7.0")
    session.add(release)
    session.commit()
    workflow = ReportWorkflowService()
    rejected = ChangelogReport(
        release_id=release.id,
        status="EVIDENCE_LINKED",
        workflow_status="PENDING_REVIEW",
        markdown_content="# rejected",
        report_json={"evidence_sufficient": True},
        evidence_count=1,
    )
    insufficient = ChangelogReport(
        release_id=release.id,
        status="INSUFFICIENT_EVIDENCE",
        workflow_status="PENDING_REVIEW",
        markdown_content="# insufficient",
        report_json={"evidence_sufficient": False},
        evidence_count=0,
    )
    session.add_all((rejected, insufficient))
    session.commit()
    workflow.reject(session, rejected.id, reviewer="reviewer", reason="Unsupported claim.")
    session.commit()
    with pytest.raises(NotificationError, match="cannot be approved"):
        workflow.approve(
            session, insufficient.id, reviewer="reviewer", reason="Not enough evidence."
        )
    service = PublicationService()
    with pytest.raises(NotificationError, match="human-approved"):
        service.publish_once(
            session,
            report_id=rejected.id,
            channel=Channel.CHANGELOG.value,
            target="@changelog_test",
            message="rejected report",
        )
