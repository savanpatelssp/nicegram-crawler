"""Safe automatic routing for internal pipeline and review notifications."""

import logging
import re
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy.orm import Session

from nicegram_crawler.core.config.settings import RuntimeSettings, TelegramConfig
from nicegram_crawler.database.models import Release, SecurityFinding
from nicegram_crawler.notifications.formatter import format_channel_message
from nicegram_crawler.notifications.publisher import (
    DeliveryResult,
    PublicationService,
    RetryPolicy,
    TelegramPublisher,
)
from nicegram_crawler.notifications.routing import Channel, ChannelRouter

LOGGER = logging.getLogger(__name__)

_SECRET_PATTERNS = (
    re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(
        r"(?i)\b(?:api[_-]?key|access[_-]?token|bot[_-]?token|client[_-]?secret|"
        r"password|secret|token)\s*[:=]\s*['\"]?[A-Za-z0-9._~+/=-]{8,}"
    ),
)
_URL_PATTERN = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)


class NotificationDispatcher:
    """Send internal notifications through the existing router and delivery ledger."""

    def __init__(
        self,
        router: ChannelRouter,
        publisher: PublicationService,
        *,
        dry_run: bool = True,
    ) -> None:
        self._router = router
        self._publisher = publisher
        self._dry_run = dry_run

    @classmethod
    def from_settings(
        cls, settings: RuntimeSettings, config: TelegramConfig
    ) -> "NotificationDispatcher":
        """Build internal delivery policy independently from public changelog mode."""
        dry_run = config.internal_mode != "ENABLED"
        token = settings.telegram_bot_token
        live_publisher = TelegramPublisher(token) if not dry_run and token else None
        publisher = PublicationService(
            retry_policy=RetryPolicy(
                max_attempts=config.max_attempts,
                max_delay_seconds=config.max_delay_seconds,
            ),
            live_publisher=live_publisher,
        )
        return cls(ChannelRouter(settings), publisher, dry_run=dry_run)

    def send(
        self,
        session: Session,
        *,
        channel: Channel,
        title: str,
        body: str,
        notification_key: str,
        event_id: str | None = None,
        report_id: str | None = None,
        pipeline_run_id: str | None = None,
        security_finding_id: str | None = None,
        source_url: str | None = None,
        evidence_refs: tuple[str, ...] = (),
        status: str = "INFO",
        confidence: str | None = None,
        warnings: tuple[str, ...] = (),
        occurred_at: datetime | None = None,
    ) -> tuple[DeliveryResult, ...]:
        """Dispatch safely; formatting, routing, or Telegram errors never escape."""
        if channel is Channel.CHANGELOG:
            LOGGER.warning("Automatic internal notifications cannot use changelog routing.")
            return ()
        try:
            route = self._router.resolve(channel)
            messages = format_channel_message(
                channel,
                _redact_text(title),
                _redact_text(body),
                source_url=_redact_url(source_url),
                evidence_refs=tuple(_redact_text(item) for item in evidence_refs),
                status=status,
                confidence=_redact_text(confidence) if confidence else None,
                warnings=tuple(_redact_text(item) for item in warnings),
                occurred_at=occurred_at,
            )
            results = self._publisher.publish_parts(
                session,
                event_id=event_id,
                report_id=report_id,
                pipeline_run_id=pipeline_run_id,
                security_finding_id=security_finding_id,
                route_channel=channel,
                target=route.target,
                messages=messages,
                notification_key=notification_key,
                dry_run=self._dry_run,
                confirmed=not self._dry_run,
            )
            return results
        except Exception as exc:
            session.rollback()
            LOGGER.warning(
                "Internal Telegram notification failed or was skipped (%s: %s).",
                type(exc).__name__,
                _redact_text(str(exc))[:300],
                extra={"channel": channel.value, "error_type": type(exc).__name__},
            )
            return ()

    def security_finding(
        self,
        session: Session,
        finding: SecurityFinding,
        *,
        occurred_at: datetime | None = None,
    ) -> tuple[DeliveryResult, ...]:
        """Route a persisted finding with its advisory, severity, evidence, and limits."""
        try:
            release = session.get(Release, finding.release_id) if finding.release_id else None
            component = finding.affected_component or "Unspecified component"
            package, separator, affected_version = component.rpartition("@")
            if not separator:
                package, affected_version = component, "not supplied"
            body_lines = [
                f"Platform: {finding.platform}",
                f"Package/component: {package}",
                f"Affected version: {affected_version}",
                f"Application release: {release.version if release else 'not linked'}",
                f"Advisory: {finding.advisory_id or 'not supplied'}",
                f"Severity: {finding.severity}",
                f"Finding status: {finding.status} · confidence: {finding.confidence}",
                f"Assessment: {finding.explanation}",
                f"Recommendation: {finding.recommendation}",
            ]
            limitations: tuple[str, ...] = ()
            if finding.status in {"ADVISORY", "POTENTIAL_CONCERN", "UNVERIFIED"}:
                limitations = (
                    "Automated advisory evidence does not establish dependency reachability "
                    "or app impact.",
                )
            return self.send(
                session,
                channel=Channel.WATCHTOWER,
                title=f"Security finding · {finding.category}",
                body="\n".join(body_lines),
                notification_key=f"security-finding:{finding.id}",
                security_finding_id=finding.id,
                source_url=finding.advisory_url,
                evidence_refs=tuple(finding.evidence_refs),
                status=finding.severity,
                confidence=finding.confidence,
                warnings=limitations,
                occurred_at=occurred_at or finding.created_at,
            )
        except Exception as exc:
            session.rollback()
            LOGGER.warning(
                "Security finding notification failed or was skipped.",
                extra={"error_type": type(exc).__name__},
            )
            return ()


def _redact_text(value: str) -> str:
    redacted = _URL_PATTERN.sub(lambda match: _redact_url(match.group(0)) or "[URL omitted]", value)
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


def _redact_url(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        safe_netloc = parsed.hostname
        if parsed.port is not None:
            safe_netloc = f"{safe_netloc}:{parsed.port}"
        safe_url = urlunsplit((parsed.scheme, safe_netloc, parsed.path, "", ""))
        for pattern in _SECRET_PATTERNS:
            safe_url = pattern.sub("[REDACTED]", safe_url)
        return safe_url
    except ValueError:
        return None
