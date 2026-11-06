"""Typed change events and explicit lifecycle transitions."""

import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ChangeKind(StrEnum):
    ADDED = "ADDED"
    MODIFIED = "MODIFIED"
    REMOVED = "REMOVED"
    UNCHANGED = "UNCHANGED"


class EventStatus(StrEnum):
    DETECTED = "DETECTED"
    NORMALIZED = "NORMALIZED"
    INVESTIGATING = "INVESTIGATING"
    ANALYZED = "ANALYZED"
    VERIFIED = "VERIFIED"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"
    IGNORED = "IGNORED"


class ItemChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    previous: Any = None
    current: Any = None


class ComparisonResult(BaseModel):
    added: list[ItemChange] = Field(default_factory=list)
    modified: list[ItemChange] = Field(default_factory=list)
    removed: list[ItemChange] = Field(default_factory=list)

    @property
    def kind(self) -> ChangeKind:
        if self.added:
            return ChangeKind.ADDED
        if self.modified:
            return ChangeKind.MODIFIED
        if self.removed:
            return ChangeKind.REMOVED
        return ChangeKind.UNCHANGED


class ChangeEvent(BaseModel):
    """Immutable event payload; dedupe key excludes the observation timestamp."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(default_factory=lambda: str(uuid4()))
    dedupe_key: str = ""
    source_id: str
    platform: str
    category: str
    detected_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    previous_artifact_ref: str | None = None
    current_artifact_ref: str | None = None
    previous_sha256: str | None = None
    current_sha256: str | None = None
    added_items: tuple[ItemChange, ...] = ()
    modified_items: tuple[ItemChange, ...] = ()
    removed_items: tuple[ItemChange, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    status: EventStatus = EventStatus.DETECTED

    @model_validator(mode="after")
    def create_dedupe_key(self) -> Self:
        if self.dedupe_key:
            return self
        stable_payload = {
            "source_id": self.source_id,
            "platform": self.platform,
            "category": self.category,
            "previous_artifact_ref": self.previous_artifact_ref,
            "current_artifact_ref": self.current_artifact_ref,
            "previous_sha256": self.previous_sha256,
            "current_sha256": self.current_sha256,
            "added_items": [item.model_dump(mode="json") for item in self.added_items],
            "modified_items": [item.model_dump(mode="json") for item in self.modified_items],
            "removed_items": [item.model_dump(mode="json") for item in self.removed_items],
        }
        encoded = json.dumps(stable_payload, sort_keys=True, separators=(",", ":")).encode()
        object.__setattr__(self, "dedupe_key", hashlib.sha256(encoded).hexdigest())
        return self


ALLOWED_TRANSITIONS: dict[EventStatus, frozenset[EventStatus]] = {
    EventStatus.DETECTED: frozenset(
        {EventStatus.NORMALIZED, EventStatus.FAILED, EventStatus.IGNORED}
    ),
    EventStatus.NORMALIZED: frozenset(
        {EventStatus.INVESTIGATING, EventStatus.FAILED, EventStatus.IGNORED}
    ),
    EventStatus.INVESTIGATING: frozenset({EventStatus.ANALYZED, EventStatus.FAILED}),
    EventStatus.ANALYZED: frozenset(
        {EventStatus.VERIFIED, EventStatus.FAILED, EventStatus.IGNORED}
    ),
    EventStatus.VERIFIED: frozenset({EventStatus.PUBLISHED, EventStatus.FAILED}),
    EventStatus.PUBLISHED: frozenset(),
    EventStatus.FAILED: frozenset({EventStatus.DETECTED}),
    EventStatus.IGNORED: frozenset(),
}


def validate_transition(current: EventStatus, target: EventStatus) -> None:
    """Raise ValueError for invalid lifecycle transitions."""
    if target not in ALLOWED_TRANSITIONS[current]:
        raise ValueError(f"Invalid event transition: {current.value} -> {target.value}")
