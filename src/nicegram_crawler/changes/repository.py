"""Transactional persistence for idempotent change events."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from nicegram_crawler.changes.models import ChangeEvent, EventStatus, validate_transition
from nicegram_crawler.core.exceptions import DatabaseError
from nicegram_crawler.database.models import ChangeEventRecord


class EventRepository:
    """Persist an event once and enforce its lifecycle at the database boundary."""

    def create_once(self, session: Session, event: ChangeEvent) -> tuple[ChangeEventRecord, bool]:
        record = ChangeEventRecord(
            id=event.id,
            dedupe_key=event.dedupe_key,
            source_id=event.source_id,
            platform=event.platform,
            category=event.category,
            detected_at=event.detected_at,
            previous_artifact_ref=event.previous_artifact_ref,
            current_artifact_ref=event.current_artifact_ref,
            previous_sha256=event.previous_sha256,
            current_sha256=event.current_sha256,
            added_items=[item.model_dump(mode="json") for item in event.added_items],
            modified_items=[item.model_dump(mode="json") for item in event.modified_items],
            removed_items=[item.model_dump(mode="json") for item in event.removed_items],
            evidence_refs=event.evidence_refs,
            status=event.status.value,
        )
        session.add(record)
        try:
            session.commit()
            session.refresh(record)
            return record, True
        except IntegrityError as exc:
            session.rollback()
            existing = session.scalar(
                select(ChangeEventRecord).where(ChangeEventRecord.dedupe_key == event.dedupe_key)
            )
            if existing is not None:
                new_refs = sorted(set(existing.evidence_refs) | set(event.evidence_refs))
                if new_refs != existing.evidence_refs:
                    existing.evidence_refs = new_refs
                    try:
                        session.commit()
                        session.refresh(existing)
                    except SQLAlchemyError as merge_exc:
                        session.rollback()
                        raise DatabaseError(
                            "Could not attach evidence to the existing event."
                        ) from merge_exc
                return existing, False
            raise DatabaseError(
                "Could not persist change event because a database constraint failed."
            ) from exc

    def transition(self, session: Session, event_id: str, target: EventStatus) -> ChangeEventRecord:
        record = session.get(ChangeEventRecord, event_id)
        if record is None:
            raise DatabaseError(f"Change event {event_id} does not exist.")
        current = EventStatus(record.status)
        validate_transition(current, target)
        record.status = target.value
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            raise DatabaseError("Could not update change event status.") from exc
        session.refresh(record)
        return record
