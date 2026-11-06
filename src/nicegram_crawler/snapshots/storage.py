"""Streaming content-addressed blob storage with no-overwrite semantics."""

import hashlib
import os
import tempfile
from pathlib import Path
from typing import BinaryIO

from nicegram_crawler.core.exceptions import SnapshotError


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> tuple[str, int]:
    """Hash a file incrementally and return its digest and byte length."""
    digest = hashlib.sha256()
    length = 0
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(chunk_size):
                digest.update(chunk)
                length += len(chunk)
    except OSError as exc:
        raise SnapshotError(f"Cannot read snapshot content at {path}: {exc}") from exc
    return digest.hexdigest(), length


class ContentAddressedStorage:
    """Store files under sha256/XX/<digest>, atomically and without replacement."""

    def __init__(self, root: Path, chunk_size: int = 1024 * 1024) -> None:
        self.root = root
        self.chunk_size = chunk_size
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, stream: BinaryIO) -> tuple[str, int, str]:
        """Stream a binary source to storage and return digest, size, and relative path."""
        fd, temporary_name = tempfile.mkstemp(prefix=".snapshot-", dir=self.root)
        digest = hashlib.sha256()
        length = 0
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as output:
                while chunk := stream.read(self.chunk_size):
                    digest.update(chunk)
                    output.write(chunk)
                    length += len(chunk)
                output.flush()
                os.fsync(output.fileno())
            checksum = digest.hexdigest()
            relative = Path("sha256") / checksum[:2] / checksum
            destination = self.root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            temporary_path.chmod(0o444)
            try:
                os.link(temporary_path, destination)
            except FileExistsError as exc:
                if destination.is_symlink():
                    raise SnapshotError(
                        "Content-addressed destination must not be a symbolic link."
                    ) from exc
                existing_hash, existing_size = sha256_file(destination, self.chunk_size)
                if existing_hash != checksum or existing_size != length:
                    raise SnapshotError(
                        f"Content-addressed object {checksum} failed integrity checks."
                    ) from exc
            temporary_path.unlink(missing_ok=True)
            return checksum, length, relative.as_posix()
        except SnapshotError:
            temporary_path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            temporary_path.unlink(missing_ok=True)
            raise SnapshotError(f"Could not store snapshot content: {exc}") from exc

    def verify(self, relative_path: str, expected_sha256: str, expected_length: int) -> bool:
        """Verify the digest and length of a stored content object."""
        path = (self.root / relative_path).resolve()
        if self.root.resolve() not in path.parents:
            raise SnapshotError("Snapshot path escapes the configured storage root.")
        digest, length = sha256_file(path, self.chunk_size)
        return digest == expected_sha256 and length == expected_length
