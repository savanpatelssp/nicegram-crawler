"""Safe HTML formatting for future Telegram messages."""

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlparse

from nicegram_crawler.core.exceptions import NotificationError
from nicegram_crawler.notifications.routing import Channel

TELEGRAM_MESSAGE_LIMIT = 4096
ALLOWED_TAGS = {"b", "i", "u", "s", "code", "pre", "blockquote", "tg-spoiler", "a"}


@dataclass(frozen=True, slots=True)
class RichText:
    """Untrusted message text; its contents are always HTML-escaped."""

    value: str


@dataclass(frozen=True, slots=True)
class RichTag:
    """A Telegram-supported formatting element with structured, safe children."""

    name: str
    children: tuple["RichNode", ...]
    href: str | None = None

    def __post_init__(self) -> None:
        if self.name not in ALLOWED_TAGS:
            raise NotificationError("Unsupported Telegram HTML element.")
        if self.name == "a":
            if self.href is None:
                raise NotificationError("Hyperlinks require an HTTP or HTTPS destination.")
            _validate_link(self.href)
        elif self.href is not None:
            raise NotificationError("Only hyperlink elements accept a destination.")


RichNode = RichText | RichTag


def text(value: str) -> RichText:
    return RichText(value)


def bold(*children: RichNode | str) -> RichTag:
    return _tag("b", children)


def italic(*children: RichNode | str) -> RichTag:
    return _tag("i", children)


def underline(*children: RichNode | str) -> RichTag:
    return _tag("u", children)


def strikethrough(*children: RichNode | str) -> RichTag:
    return _tag("s", children)


def inline_code(*children: RichNode | str) -> RichTag:
    return _tag("code", children)


def code_block(*children: RichNode | str) -> RichTag:
    return _tag("pre", children)


def blockquote(*children: RichNode | str) -> RichTag:
    return _tag("blockquote", children)


def spoiler(*children: RichNode | str) -> RichTag:
    return _tag("tg-spoiler", children)


def hyperlink(url: str, *children: RichNode | str) -> RichTag:
    return RichTag("a", _normalize_children(children), href=url)


def format_message(
    title: str,
    body: str,
    *,
    source_url: str | None = None,
    hashtags: tuple[str, ...] = (),
    max_length: int = 4096,
) -> str:
    """Format a Telegram HTML message and truncate only untrusted text content."""
    if max_length < 64 or max_length > 4096:
        raise NotificationError("Telegram message limit must be between 64 and 4096 characters.")
    link = ""
    if source_url:
        _validate_link(source_url)
        link = f'\n<a href="{html.escape(source_url, quote=True)}">Source</a>'
    tags: list[str] = []
    for tag in hashtags:
        normalized = re.sub(r"[^A-Za-z0-9_]", "", tag.lstrip("#"))
        if normalized:
            tags.append(f"#{normalized}")
    footer = f"\n{' '.join(tags)}" if tags else ""
    safe_title = html.escape(title)

    def render(candidate: str) -> str:
        return f"<b>{safe_title}</b>\n\n{html.escape(candidate)}{link}{footer}"

    result = render(body)
    if len(result) <= max_length:
        return result
    low, high = 0, len(body)
    best = ""
    while low <= high:
        middle = (low + high) // 2
        candidate = body[:middle].rstrip() + "…"
        rendered = render(candidate)
        if len(rendered) <= max_length:
            best = rendered
            low = middle + 1
        else:
            high = middle - 1
    if not best:
        raise NotificationError(
            "Title and source link exceed the configured Telegram message limit."
        )
    return best


def format_rich_messages(
    title: str,
    body: str | Sequence[RichNode],
    *,
    source_url: str | None = None,
    hashtags: tuple[str, ...] = (),
    max_length: int = TELEGRAM_MESSAGE_LIMIT,
    include_footer: bool = True,
) -> tuple[str, ...]:
    """Render trusted structure and split into independently valid Telegram HTML messages."""
    _validate_message_limit(max_length)
    nodes: list[RichNode] = [bold(text(title)), text("\n\n")]
    nodes.extend((text(body),) if isinstance(body, str) else body)
    if source_url:
        _validate_link(source_url)
        nodes.extend((text("\n"), hyperlink(source_url, text("Source"))))
    normalized_tags = _hashtags(hashtags)
    if normalized_tags:
        nodes.append(text("\n" + " ".join(normalized_tags)))
    if include_footer:
        nodes.append(
            text(
                "\n\n━━━━━━━━━━━━━━━━━━━━\n"
                "Evidence-driven Release Intelligence\n"
                "⚡ Powered by SP NET INC.\n"
                "Independent project · Not affiliated with Nicegram\n"
                "━━━━━━━━━━━━━━━━━━━━"
            )
        )
    return _split_rich_nodes(nodes, max_length)


def format_channel_message(
    channel: Channel,
    title: str,
    body: str | Sequence[RichNode],
    *,
    source_url: str | None = None,
    evidence_refs: Sequence[str] = (),
    status: str = "INFO",
    confidence: str | None = None,
    warnings: Sequence[str] = (),
    occurred_at: datetime | None = None,
    max_length: int = TELEGRAM_MESSAGE_LIMIT,
) -> tuple[str, ...]:
    """Apply one consistent, attributed template for any named crawler channel."""
    channel_labels = {
        Channel.CHANGELOG: ("📣", "RELEASE UPDATE"),
        Channel.SYSTEM_LOGS: ("⚙️", "SYSTEM STATUS"),
        Channel.WATCHTOWER: ("🚨", "ALERT"),
        Channel.INTELLIGENCE: ("🔬", "INVESTIGATION"),
        Channel.REVIEW_DESK: ("📝", "PENDING REVIEW"),
    }
    status_icons = {
        "SUCCESS": "✅",
        "SUCCEEDED": "✅",
        "APPROVED": "✅",
        "PENDING": "🟡",
        "PENDING_REVIEW": "🟡",
        "WARNING": "⚠️",
        "FAILED": "❌",
        "REJECTED": "⛔",
        "INFO": "ℹ️",
    }
    instant = occurred_at or datetime.now(UTC)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    timestamp = instant.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    channel_icon, channel_label = channel_labels[channel]
    normalized_status = status.strip().upper()
    # Review Desk's channel label already communicates this common state.
    repeated_review_status = (
        channel is Channel.REVIEW_DESK and normalized_status == "PENDING_REVIEW"
    )
    status_prefix = "" if repeated_review_status else (
        f"{status_icons.get(normalized_status, 'ℹ️')} {normalized_status} · "
    )
    nodes: list[RichNode] = [
        text(f"{status_prefix}{timestamp}\n"),
        bold(text(title)),
        text("\n\n"),
    ]
    nodes.extend((text(body),) if isinstance(body, str) else body)
    if confidence:
        nodes.extend((text("\n\nConfidence: "), bold(text(confidence))))
    if source_url:
        _validate_link(source_url)
        nodes.extend((text("\nSource: "), hyperlink(source_url, text(source_url))))
    if evidence_refs:
        nodes.extend((text("\nEvidence: "), inline_code(text(", ".join(evidence_refs)))))
    if warnings:
        nodes.extend((text("\n\nWarnings:\n"),))
        for warning in warnings:
            nodes.extend((text("• "), text(warning), text("\n")))
    return format_rich_messages(
        f"{channel_icon} {channel_label}",
        nodes,
        max_length=max_length,
        include_footer=True,
    )


def _tag(name: str, children: Sequence[RichNode | str]) -> RichTag:
    return RichTag(name, _normalize_children(children))


def _normalize_children(children: Sequence[RichNode | str]) -> tuple[RichNode, ...]:
    return tuple(text(child) if isinstance(child, str) else child for child in children)


def _validate_message_limit(max_length: int) -> None:
    if max_length < 128 or max_length > TELEGRAM_MESSAGE_LIMIT:
        raise NotificationError(
            "Telegram rich message limit must be between 128 and 4096 characters."
        )


def _validate_link(url: str) -> None:
    # Reject raw whitespace/control characters before urlparse, which otherwise
    # silently strips some of them and can change how a client interprets a URL.
    if not url or any(
        character.isspace() or ord(character) < 0x20 or ord(character) == 0x7F
        for character in url
    ):
        raise NotificationError("Links must use an absolute HTTP or HTTPS URL without credentials.")
    try:
        parsed = urlparse(url)
        # Accessing .port also validates malformed or out-of-range ports.
        _ = parsed.port
        is_valid = (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and "\\" not in parsed.netloc
        )
    except ValueError:
        is_valid = False
    if not is_valid:
        raise NotificationError("Links must use an absolute HTTP or HTTPS URL without credentials.")


def _hashtags(hashtags: tuple[str, ...]) -> list[str]:
    values: list[str] = []
    for tag_value in hashtags:
        normalized = re.sub(r"[^A-Za-z0-9_]", "", tag_value.lstrip("#"))
        if normalized:
            values.append(f"#{normalized}")
    return values


def _split_rich_nodes(nodes: Sequence[RichNode], max_length: int) -> tuple[str, ...]:
    chunks: list[str] = []
    current = ""
    visible_characters = 0
    active: list[tuple[str, str]] = []

    def reopen_markup() -> str:
        return "".join(opening for opening, _ in active)

    def closing_markup(stack: Sequence[tuple[str, str]]) -> str:
        return "".join(closing for _, closing in reversed(stack))

    def flush() -> None:
        nonlocal current, visible_characters
        rendered = current + closing_markup(active)
        if visible_characters and rendered:
            chunks.append(rendered)
        current = reopen_markup()
        visible_characters = 0

    def add_piece(piece: str, closing_stack: Sequence[tuple[str, str]], *, visible: bool) -> None:
        nonlocal current, visible_characters
        suffix = closing_markup(closing_stack)
        if len(current) + len(piece) + len(suffix) > max_length:
            flush()
        if len(current) + len(piece) + len(suffix) > max_length:
            raise NotificationError("Rich message structure exceeds Telegram's message limit.")
        current += piece
        if visible:
            visible_characters += 1

    def visit(node: RichNode) -> None:
        if isinstance(node, RichText):
            for character in node.value:
                escaped = html.escape(character, quote=False)
                add_piece(escaped, active, visible=True)
            return
        if len(active) >= 12:
            raise NotificationError("Rich message formatting is nested too deeply.")
        if node.name == "a":
            assert node.href is not None
            opening = f'<a href="{html.escape(node.href, quote=True)}">'
        else:
            opening = f"<{node.name}>"
        closing = f"</{node.name}>"
        pair = (opening, closing)
        add_piece(opening, [*active, pair], visible=False)
        active.append(pair)
        for child in node.children:
            visit(child)
        # A flush closes and reopens current elements, so the same closing token is safe.
        add_piece(closing, active[:-1], visible=False)
        active.pop()

    for component in nodes:
        visit(component)
    final = current + closing_markup(active)
    if visible_characters and final:
        chunks.append(final)
    if not chunks:
        raise NotificationError("Telegram message content cannot be empty.")
    return tuple(chunks)
