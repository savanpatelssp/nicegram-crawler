"""Centralized Telegram publishing, durable delivery records, and duplicate suppression."""

import hashlib
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nicegram_crawler.core.exceptions import DatabaseError, NotificationError
import re

_SECRET_RE = re.compile(r"(?i)(token|secret|password|api[_-]?key|authorization|bearer)\s*[:=]?\s*[^\s]+")

from nicegram_crawler.database.models import (
    ChangelogReport,
    NotificationDelivery,
    PipelineRun,
    ReportWorkflowEvent,
    SecurityFinding,
)
from nicegram_crawler.intelligence.review import report_content_sha256
from nicegram_crawler.notifications.routing import Channel, ChannelRouter


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    delivery_id: str
    status: str
    duplicate: bool
    external_message_id: str | None = None
    channel: str = "telegram"
    attempt_count: int = 0


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Bounded exponential-backoff contract for future network publishers."""

    max_attempts: int = 3
    initial_delay_seconds: float = 1.0
    max_delay_seconds: float = 30.0

    def __post_init__(self) -> None:
        if not 1 <= self.max_attempts <= 10:
            raise ValueError("max_attempts must be between 1 and 10.")
        if self.initial_delay_seconds < 0 or self.max_delay_seconds < self.initial_delay_seconds:
            raise ValueError(
                "Retry delays must be non-negative and max delay must be >= initial delay."
            )


class Publisher(Protocol):
    def publish(self, target: str, message: str, retry_policy: RetryPolicy) -> str: ...


class DryRunPublisher:
    """A safe publisher that records intent but never opens a network connection."""

    def publish(self, target: str, message: str, retry_policy: RetryPolicy | None = None) -> str:
        if not target.strip() or not message.strip():
            raise NotificationError(
                "A non-empty target and message are required for dry-run publishing."
            )
        return "DRY_RUN"


class TelegramPublisher:
    """Minimal Bot API client. Never includes the credential in an error message."""

    def __init__(self, bot_token: str, *, client: httpx.Client | None = None) -> None:
        if not bot_token.strip():
            raise NotificationError("A Telegram bot token is required for live operations.")
        self._token = bot_token
        self._client = client
        self.last_attempt_count = 0

    def get_me(self) -> dict[str, object]:
        """Perform Telegram's side-effect-free getMe credential check."""
        payload = self._request("getMe", {})
        result = payload.get("result")
        if not isinstance(result, dict):
            raise NotificationError("Telegram getMe returned an invalid response.")
        return result

    def get_chat(self, target: str) -> dict[str, object]:
        """Check a configured destination with Telegram's side-effect-free getChat method."""
        if not target.strip():
            raise NotificationError("A Telegram destination is required for getChat.")
        payload = self._request("getChat", {"chat_id": target})
        result = payload.get("result")
        if not isinstance(result, dict):
            raise NotificationError("Telegram getChat returned an invalid response.")
        return result

    def get_chat_member(self, target: str, user_id: int) -> dict[str, object]:
        """Read one bot membership record without posting or changing channel state."""
        if not target.strip() or user_id <= 0:
            raise NotificationError("A Telegram destination and positive user ID are required.")
        payload = self._request("getChatMember", {"chat_id": target, "user_id": user_id})
        result = payload.get("result")
        if not isinstance(result, dict):
            raise NotificationError("Telegram getChatMember returned an invalid response.")
        return result

    def publish(self, target: str, message: str, retry_policy: RetryPolicy | None = None) -> str:
        if not target.strip() or not message.strip():
            raise NotificationError(
                "A non-empty target and message are required for Telegram publishing."
            )
        policy = retry_policy or RetryPolicy()
        if len(message) > 4096:
            raise NotificationError("Telegram message exceeds the 4096-character Bot API limit.")
        self.last_attempt_count = 0
        for attempt in range(policy.max_attempts):
            self.last_attempt_count = attempt + 1
            try:
                payload = self._request(
                    "sendMessage",
                    {
                        "chat_id": target,
                        "text": message,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                    },
                    allow_error=True,
                )
            except NotificationError:
                if attempt + 1 >= policy.max_attempts:
                    raise
                time.sleep(
                    min(policy.initial_delay_seconds * (2**attempt), policy.max_delay_seconds)
                )
                continue
            if payload.get("ok") is True:
                result = payload.get("result")
                if isinstance(result, dict) and result.get("message_id") is not None:
                    return str(result["message_id"])
                raise NotificationError("Telegram accepted a message but omitted its message ID.")
            parameters = payload.get("parameters", {})
            retry_after = parameters.get("retry_after") if isinstance(parameters, dict) else None
            retryable = payload.get("retryable") is True or isinstance(retry_after, (int, float))
            if attempt + 1 >= policy.max_attempts or not retryable:
                raise NotificationError(
                    "Telegram rejected the message "
                    f"(error code {payload.get('error_code', 'unknown')})."
                )
            delay = (
                float(retry_after)
                if isinstance(retry_after, (int, float))
                else policy.initial_delay_seconds * (2**attempt)
            )
            time.sleep(min(delay, policy.max_delay_seconds))
        raise NotificationError("Telegram retry policy was exhausted.")

    def _request(
        self, method: str, body: dict[str, object], *, allow_error: bool = False
    ) -> dict[str, object]:
        url = f"https://api.telegram.org/bot{self._token}/{method}"
        client = self._client
        owns_client = client is None
        if client is None:
            client = httpx.Client(timeout=httpx.Timeout(20.0, connect=8.0))
        try:
            response = client.post(url, json=body)
            if response.status_code >= 500 and allow_error:
                return {"ok": False, "error_code": response.status_code, "retryable": True}
            if response.status_code >= 500:
                raise NotificationError("Telegram API is temporarily unavailable.")
            payload = response.json()
            if not isinstance(payload, dict):
                raise NotificationError("Telegram API returned an invalid response.")
            if response.status_code >= 400 and not allow_error:
                raise NotificationError("Telegram credential check failed.")
            if not allow_error and payload.get("ok") is not True:
                raise NotificationError("Telegram credential check failed.")
            return payload
        except NotificationError:
            raise
        except Exception as exc:
            raise NotificationError(f"Telegram request failed ({type(exc).__name__}).") from exc
        finally:
            if owns_client:
                client.close()



def _sanitize_error(value: str) -> str:
    redacted = _SECRET_RE.sub("[REDACTED]", value)
    return " ".join(redacted.split())
class PublicationService:
    """Record each (event, channel, target) once through one centralized publisher."""

    def __init__(
        self,
        dry_run_publisher: Publisher | None = None,
        retry_policy: RetryPolicy | None = None,
        live_publisher: Publisher | None = None,
    ) -> None:
        self.publisher = dry_run_publisher or DryRunPublisher()
        self.retry_policy = retry_policy or RetryPolicy()
        self.live_publisher = live_publisher

    def publish_once(
        self,
        session: Session,
        *,
        event_id: str | None = None,
        report_id: str | None = None,
        pipeline_run_id: str | None = None,
        security_finding_id: str | None = None,
        target: str,
        message: str,
        channel: str = "telegram",
        part_index: int = 0,
        notification_key: str | None = None,
        dry_run: bool = True,
        confirmed: bool = False,
    ) -> DeliveryResult:
        references = (event_id, report_id, pipeline_run_id, security_finding_id)
        if sum(reference is not None for reference in references) != 1:
            raise NotificationError("Exactly one notification object reference must be supplied.")
        if not dry_run and not confirmed:
            raise NotificationError(
                "Live Telegram delivery is disabled unless explicitly confirmed."
            )
        if part_index < 0:
            raise NotificationError("Message part index cannot be negative.")
        known_channels = {item.value for item in Channel} | {"telegram"}
        if channel not in known_channels:
            raise NotificationError("Unknown Telegram channel identifier.")
        if len(message) > 4096:
            raise NotificationError("Telegram message exceeds the 4096-character Bot API limit.")
        if channel == Channel.CHANGELOG.value and report_id is None:
            raise NotificationError(
                "Only approved release reports can use the public changelog channel."
            )
        if security_finding_id is not None and channel != Channel.WATCHTOWER.value:
            raise NotificationError("Security findings can only be routed to Watchtower.")
        if notification_key is not None and (
            not notification_key.strip() or len(notification_key) > 200
        ):
            raise NotificationError("Notification idempotency labels must contain 1 to 200 chars.")
        if channel in {Channel.CHANGELOG.value, "telegram"} and report_id is not None:
            report = session.get(ChangelogReport, report_id)
            if report is None:
                raise NotificationError("Changelog report was not found.")
            if report.workflow_status not in {"APPROVED", "PUBLISHED"}:
                raise NotificationError("Only human-approved reports can enter the public channel.")
            approval = session.scalar(
                select(ReportWorkflowEvent)
                .where(
                    ReportWorkflowEvent.report_id == report.id,
                    ReportWorkflowEvent.to_status == "APPROVED",
                )
                .order_by(ReportWorkflowEvent.occurred_at.desc(), ReportWorkflowEvent.id.desc())
                .limit(1)
            )
            if approval is None or approval.content_sha256 != report_content_sha256(report):
                raise NotificationError(
                    "Report content does not match the version approved for public delivery."
                )
            report_was_published = report.workflow_status == "PUBLISHED"
        else:
            report_was_published = False
        if pipeline_run_id is not None and session.get(PipelineRun, pipeline_run_id) is None:
            raise NotificationError("Pipeline run was not found.")
        if (
            security_finding_id is not None
            and session.get(SecurityFinding, security_finding_id) is None
        ):
            raise NotificationError("Security finding was not found.")
        publisher = self.publisher if dry_run else self.live_publisher
        if publisher is None:
            raise NotificationError(
                "Live Telegram delivery is disabled unless a bot is configured."
            )
        if event_id is not None:
            object_ref = f"event:{event_id}"
        elif report_id is not None:
            object_ref = f"report:{report_id}"
        elif pipeline_run_id is not None:
            object_ref = f"pipeline_run:{pipeline_run_id}"
        elif security_finding_id is not None:
            object_ref = f"security_finding:{security_finding_id}"
        else:
            object_ref = f"notification:{notification_key}"
        if channel == "telegram" and part_index == 0 and notification_key is None:
            # Keep existing single-channel idempotency keys stable for compatibility.
            key_input = f"telegram\0{target}\0{object_ref}".encode()
        else:
            notification_suffix = f"\0{notification_key}" if notification_key else ""
            key_input = (
                f"telegram\0{channel}\0{target}\0{object_ref}"
                f"{notification_suffix}\0{part_index}"
            ).encode()
        idempotency_key = hashlib.sha256(key_input).hexdigest()
        existing = session.scalar(
            select(NotificationDelivery).where(
                NotificationDelivery.idempotency_key == idempotency_key
            )
        )
        if (
            existing is None
            and channel != "telegram"
            and part_index == 0
            and notification_key is None
        ):
            legacy_key = hashlib.sha256(f"telegram\0{target}\0{object_ref}".encode()).hexdigest()
            legacy_delivery = session.scalar(
                select(NotificationDelivery).where(
                    NotificationDelivery.idempotency_key == legacy_key
                )
            )
            if legacy_delivery is not None:
                if legacy_delivery.status not in {"FAILED", "DRY_RUN"} or dry_run:
                    return DeliveryResult(
                        legacy_delivery.id,
                        legacy_delivery.status,
                        True,
                        legacy_delivery.external_message_id,
                        legacy_delivery.channel,
                        legacy_delivery.attempt_count,
                    )
                existing = legacy_delivery
                existing.idempotency_key = idempotency_key
        if report_was_published and existing is None:
            raise NotificationError(
                "Published report has no matching delivery record; refusing resend."
            )
        if existing is not None and existing.status not in {"FAILED", "DRY_RUN"}:
            return DeliveryResult(
                existing.id,
                existing.status,
                True,
                existing.external_message_id,
                existing.channel,
                existing.attempt_count,
            )
        if existing is not None and existing.status == "DRY_RUN" and dry_run:
            return DeliveryResult(
                existing.id,
                existing.status,
                True,
                existing.external_message_id,
                existing.channel,
                existing.attempt_count,
            )
        content_hash = hashlib.sha256(message.encode("utf-8")).hexdigest()
        row = existing or NotificationDelivery(
            event_id=event_id,
            report_id=report_id,
            pipeline_run_id=pipeline_run_id,
            security_finding_id=security_finding_id,
            channel=channel,
            target=target,
            idempotency_key=idempotency_key,
            status="PENDING",
            attempt_count=0,
            content_sha256=content_hash,
        )
        if existing is None:
            session.add(row)
            try:
                session.commit()
                session.refresh(row)
            except IntegrityError as exc:
                session.rollback()
                raced = session.scalar(
                    select(NotificationDelivery).where(
                        NotificationDelivery.idempotency_key == idempotency_key
                    )
                )
                if raced is None:
                    raise DatabaseError(
                        "Could not reserve a notification delivery record."
                    ) from exc
                return DeliveryResult(
                    raced.id,
                    raced.status,
                    True,
                    raced.external_message_id,
                    raced.channel,
                    raced.attempt_count,
                )
        row.channel = channel
        row.target = target
        row.event_id = event_id
        row.report_id = report_id
        row.pipeline_run_id = pipeline_run_id
        row.security_finding_id = security_finding_id
        row.content_sha256 = content_hash
        row.status = "PENDING"
        row.error_summary = None
        if existing is not None:
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise DatabaseError("Could not reserve a notification retry.") from exc
        try:
            external_id = publisher.publish(target, message, self.retry_policy)
            status = "DRY_RUN" if dry_run else "DELIVERED"
            error_summary = None
            delivered_at = None if dry_run else datetime.now(UTC)
        except Exception as exc:
            status = "FAILED"
            external_id = None
            detail = str(exc).strip()
            if isinstance(exc, NotificationError) and detail:
                detail = _sanitize_error(detail)[:240]
            else:
                detail = type(exc).__name__
            error_summary = f"Telegram delivery failed: {detail}"
            delivered_at = None
        attempt_count = 0 if dry_run else max(1, int(getattr(publisher, "last_attempt_count", 1)))
        row.attempt_count += attempt_count
        row.status = status
        row.external_message_id = None if dry_run else external_id
        row.error_summary = error_summary
        row.delivered_at = delivered_at
        try:
            session.commit()
            session.refresh(row)
            result = DeliveryResult(
                row.id,
                row.status,
                False,
                row.external_message_id,
                row.channel,
                row.attempt_count,
            )
            if status == "FAILED":
                raise NotificationError(error_summary or "Telegram delivery failed.")
            return result
        except IntegrityError as exc:
            session.rollback()
            existing = session.scalar(
                select(NotificationDelivery).where(
                    NotificationDelivery.idempotency_key == idempotency_key
                )
            )
            if existing is None:
                raise DatabaseError(
                    "Could not record notification delivery due to a database constraint."
                ) from exc
            return DeliveryResult(
                existing.id,
                existing.status,
                True,
                existing.external_message_id,
                existing.channel,
                existing.attempt_count,
            )

    def publish_parts(
        self,
        session: Session,
        *,
        event_id: str | None = None,
        report_id: str | None = None,
        pipeline_run_id: str | None = None,
        security_finding_id: str | None = None,
        route_channel: Channel,
        target: str,
        messages: Sequence[str],
        notification_key: str | None = None,
        dry_run: bool = True,
        confirmed: bool = False,
    ) -> tuple[DeliveryResult, ...]:
        """Publish explicit message parts as independently idempotent deliveries."""
        if not messages:
            raise NotificationError("At least one Telegram message part is required.")
        return tuple(
            self.publish_once(
                session,
                event_id=event_id,
                report_id=report_id,
                pipeline_run_id=pipeline_run_id,
                security_finding_id=security_finding_id,
                channel=route_channel.value,
                part_index=index,
                target=target,
                message=message,
                notification_key=notification_key,
                dry_run=dry_run,
                confirmed=confirmed,
            )
            for index, message in enumerate(messages)
        )

    def publish_to_channels(
        self,
        session: Session,
        *,
        router: ChannelRouter,
        channels: Sequence[Channel],
        event_id: str | None = None,
        report_id: str | None = None,
        pipeline_run_id: str | None = None,
        security_finding_id: str | None = None,
        message: str,
        notification_key: str | None = None,
        dry_run: bool = True,
        confirmed: bool = False,
    ) -> dict[Channel, DeliveryResult]:
        """Deliver to exactly the channels named by the caller."""
        results: dict[Channel, DeliveryResult] = {}
        for route in router.resolve_many(channels):
            results[route.channel] = self.publish_once(
                session,
                event_id=event_id,
                report_id=report_id,
                pipeline_run_id=pipeline_run_id,
                security_finding_id=security_finding_id,
                channel=route.channel.value,
                target=route.target,
                message=message,
                notification_key=notification_key,
                dry_run=dry_run,
                confirmed=confirmed,
            )
        return results
