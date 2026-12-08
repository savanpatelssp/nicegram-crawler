"""Named Telegram destinations resolved from environment-backed settings."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from nicegram_crawler.core.config.settings import RuntimeSettings
from nicegram_crawler.core.exceptions import NotificationError


class Channel(StrEnum):
    CHANGELOG = "changelog"
    SYSTEM_LOGS = "system_logs"
    WATCHTOWER = "watchtower"
    INTELLIGENCE = "intelligence"
    REVIEW_DESK = "review_desk"


ENVIRONMENT_FIELDS: dict[Channel, tuple[str, ...]] = {
    Channel.CHANGELOG: ("telegram_channel_crawler_id", "telegram_channel_changelog_id"),
    Channel.SYSTEM_LOGS: ("telegram_channel_system_logs_id",),
    Channel.WATCHTOWER: ("telegram_channel_watchtower_id",),
    Channel.INTELLIGENCE: ("telegram_channel_intelligence_id",),
    Channel.REVIEW_DESK: ("telegram_channel_review_desk_id",),
}


@dataclass(frozen=True, slots=True)
class ChannelRoute:
    channel: Channel
    target: str


class ChannelRouter:
    """Resolve channels without exposing destination identifiers in errors or status output."""

    def __init__(self, settings: RuntimeSettings) -> None:
        self._settings = settings

    def resolve(self, channel: Channel) -> ChannelRoute:
        for field in ENVIRONMENT_FIELDS[channel]:
            value = getattr(self._settings, field)
            if value:
                return ChannelRoute(channel, value)
        # Safe fallback: internal channels can reuse the main crawler channel when a
        # dedicated channel is not configured. Public changelog never falls back.
        if channel is not Channel.CHANGELOG:
            for fallback in ("telegram_channel_crawler_id", "telegram_channel_changelog_id"):
                value = getattr(self._settings, fallback, None)
                if value:
                    return ChannelRoute(channel, value)
        variables = ", ".join(field.upper() for field in ENVIRONMENT_FIELDS[channel])
        raise NotificationError(
            f"Telegram destination for {channel.value} is not configured ({variables})."
        )

    def configured(self) -> dict[Channel, bool]:
        return {
            channel: any(getattr(self._settings, field) for field in fields)
            for channel, fields in ENVIRONMENT_FIELDS.items()
        }

    def resolve_many(self, channels: Iterable[Channel]) -> tuple[ChannelRoute, ...]:
        """Resolve only the explicitly supplied channels; no implicit broadcast exists."""
        selected = tuple(channels)
        if not selected:
            raise NotificationError("Choose at least one Telegram channel explicitly.")
        if len(set(selected)) != len(selected):
            raise NotificationError("A Telegram channel can appear only once in a delivery batch.")
        return tuple(self.resolve(channel) for channel in selected)
