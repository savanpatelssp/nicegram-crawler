import hashlib
import io
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from nicegram_crawler.core.exceptions import DatabaseError, SnapshotError
from nicegram_crawler.database.models import Snapshot, Source
from nicegram_crawler.snapshots.manager import SnapshotManager
from nicegram_crawler.snapshots.storage import ContentAddressedStorage, sha256_file


def test_sha256_calculations_and_streaming_storage(tmp_path: Path) -> None:
    payload = b"an artifact body"
    digest, size = sha256_file(_write(tmp_path / "input.bin", payload))
    assert digest == hashlib.sha256(payload).hexdigest()
    assert size == len(payload)
    storage = ContentAddressedStorage(tmp_path / "objects", chunk_size=3)
    stored_digest, stored_size, relative = storage.put(io.BytesIO(payload))
    assert (stored_digest, stored_size) == (digest, size)
    assert storage.verify(relative, digest, size)


def test_snapshot_creation_is_content_addressed_and_integrity_checked(
    tmp_path: Path, session: Session
) -> None:
    session.add(Source(id="android-test", name="Android test", platform="android"))
    session.commit()
    manager = SnapshotManager(tmp_path / "snapshots")
    first = manager.create(
        session,
        source_id="android-test",
        content=io.BytesIO(b"apk-ish bytes"),
        version="v-test",
        metadata={"kind": "fixture"},
    )
    second = manager.create(
        session,
        source_id="android-test",
        content=io.BytesIO(b"apk-ish bytes"),
        previous_snapshot_id=first.id,
    )
    assert first.sha256 == second.sha256
    assert first.content_path == second.content_path
    assert first.id != second.id
    assert manager.verify(first)
    first_row = session.get(Snapshot, first.id)
    assert first_row is not None
    first_row.version = "rewritten"
    with pytest.raises(ValueError, match="immutable"):
        session.commit()
    session.rollback()
    blob = tmp_path / "snapshots" / first.content_path
    blob.chmod(0o644)
    blob.write_bytes(b"tampered")
    with pytest.raises(SnapshotError, match="failed"):
        manager.verify(first)


def test_snapshot_metadata_respects_source_foreign_key(tmp_path: Path, session: Session) -> None:
    manager = SnapshotManager(tmp_path / "snapshots")
    with pytest.raises(DatabaseError, match="transaction failed"):
        manager.create(session, source_id="missing", content=io.BytesIO(b"x"))


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path
