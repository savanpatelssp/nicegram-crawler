from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session

from nicegram_crawler.changes.detector import BinaryArtifact, compare_binary, compare_structured
from nicegram_crawler.changes.models import (
    ChangeEvent,
    ChangeKind,
    EventStatus,
    validate_transition,
)
from nicegram_crawler.changes.repository import EventRepository
from nicegram_crawler.core.exceptions import DatabaseError
from nicegram_crawler.database.models import Source


@pytest.mark.parametrize(
    ("previous", "current", "expected"),
    [
        ({}, {"new": 1}, ChangeKind.ADDED),
        ({"same": 1}, {"same": 2}, ChangeKind.MODIFIED),
        ({"gone": 1}, {}, ChangeKind.REMOVED),
        ({"same": {"nested": True}}, {"same": {"nested": True}}, ChangeKind.UNCHANGED),
    ],
)
def test_structured_comparison_cases(previous, current, expected) -> None:
    assert compare_structured(previous, current).kind == expected


def test_binary_comparison_uses_hash_and_metadata() -> None:
    old = BinaryArtifact("a" * 64, 4, {"version": "one"})
    same = BinaryArtifact("a" * 64, 4, {"version": "one"})
    changed = BinaryArtifact("b" * 64, 5, {"version": "two"})
    assert compare_binary(old, same).kind == ChangeKind.UNCHANGED
    assert compare_binary(old, changed).kind == ChangeKind.MODIFIED
    assert compare_binary(None, old).kind == ChangeKind.ADDED
    assert compare_binary(old, None).kind == ChangeKind.REMOVED


def test_event_deduplication_and_status_transitions(session: Session) -> None:
    session.add(Source(id="android", name="Android", platform="android"))
    session.commit()
    repository = EventRepository()
    event = ChangeEvent(
        source_id="android",
        platform="android",
        category="artifact",
        current_sha256="a" * 64,
        detected_at=datetime(2025, 1, 1, tzinfo=UTC),
    )
    duplicate = ChangeEvent(
        source_id="android",
        platform="android",
        category="artifact",
        current_sha256="a" * 64,
        detected_at=datetime(2025, 1, 2, tzinfo=UTC),
        evidence_refs=("evidence-2",),
    )
    event = event.model_copy(update={"evidence_refs": ("evidence-1",)})
    first, created = repository.create_once(session, event)
    again, created_again = repository.create_once(session, duplicate)
    assert created and not created_again
    assert first.id == again.id
    assert again.evidence_refs == ["evidence-1", "evidence-2"]
    assert repository.transition(session, first.id, EventStatus.NORMALIZED).status == "NORMALIZED"
    with pytest.raises(ValueError, match="Invalid event transition"):
        repository.transition(session, first.id, EventStatus.PUBLISHED)


def test_invalid_source_rejected_by_event_foreign_key(session: Session) -> None:
    with pytest.raises(DatabaseError, match="constraint"):
        EventRepository().create_once(
            session,
            ChangeEvent(source_id="missing", platform="android", category="release"),
        )


def test_failed_event_can_be_requeued_but_published_is_terminal() -> None:
    validate_transition(EventStatus.FAILED, EventStatus.DETECTED)
    with pytest.raises(ValueError):
        validate_transition(EventStatus.PUBLISHED, EventStatus.DETECTED)
