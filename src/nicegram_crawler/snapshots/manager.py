"""Snapshot metadata coordination with SQLAlchemy."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from nicegram_crawler.core.exceptions import DatabaseError, SnapshotError
from nicegram_crawler.database.models import Snapshot
from nicegram_crawler.snapshots.storage import ContentAddressedStorage


class SnapshotMetadata(BaseModel):
    id: str
    source_id: str
    crawl_id: str | None
    sha256: str
    content_path: str
    content_length: int
    mime_type: str | None
    version: str | None
    previous_snapshot_id: str | None
    metadata: dict[str, Any]
    captured_at: datetime


class SnapshotManager:
    """Write immutable blobs and corresponding snapshot rows."""

    def __init__(self, storage_root: Path) -> None:
        self.storage = ContentAddressedStorage(storage_root)

    def create(
        self,
        session: Session,
        *,
        source_id: str,
        content: BinaryIO,
        crawl_id: str | None = None,
        version: str | None = None,
        previous_snapshot_id: str | None = None,
        mime_type: str | None = None,
        metadata: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> SnapshotMetadata:
        sha256, length, content_path = self.storage.put(content)
        row = Snapshot(
            source_id=source_id,
            crawl_id=crawl_id,
            sha256=sha256,
            content_path=content_path,
            content_length=length,
            mime_type=mime_type,
            version=version,
            previous_snapshot_id=previous_snapshot_id,
            metadata_json=metadata or {},
            captured_at=datetime.now(UTC),
        )
        session.add(row)
        try:
            if commit:
                session.commit()
                session.refresh(row)
            else:
                session.flush()
        except SQLAlchemyError as exc:
            session.rollback()
            raise DatabaseError(
                "Snapshot content was stored, but its metadata transaction failed."
            ) from exc
        return self._to_metadata(row)

    def verify(self, snapshot: Snapshot | SnapshotMetadata) -> bool:
        """Check stored bytes against snapshot metadata, raising on corruption."""
        path = snapshot.content_path
        checksum = snapshot.sha256
        length = snapshot.content_length
        if not self.storage.verify(path, checksum, length):
            raise SnapshotError(f"Snapshot {snapshot.id} failed SHA-256 or length verification.")
        return True

    def load_json(
        self, snapshot: Snapshot | SnapshotMetadata, *, max_bytes: int = 20_000_000
    ) -> dict[str, Any]:
        """Load a verified, bounded JSON snapshot object."""
        if snapshot.content_length > max_bytes:
            raise SnapshotError(f"Snapshot {snapshot.id} exceeds the {max_bytes}-byte read limit.")
        self.verify(snapshot)
        path = (self.storage.root / snapshot.content_path).resolve()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise SnapshotError(f"Snapshot {snapshot.id} is not readable JSON.") from exc
        if not isinstance(payload, dict):
            raise SnapshotError(f"Snapshot {snapshot.id} does not contain a JSON object.")
        return payload

    @staticmethod
    def _to_metadata(row: Snapshot) -> SnapshotMetadata:
        return SnapshotMetadata(
            id=row.id,
            source_id=row.source_id,
            crawl_id=row.crawl_id,
            sha256=row.sha256,
            content_path=row.content_path,
            content_length=row.content_length,
            mime_type=row.mime_type,
            version=row.version,
            previous_snapshot_id=row.previous_snapshot_id,
            metadata=row.metadata_json,
            captured_at=row.captured_at,
        )
