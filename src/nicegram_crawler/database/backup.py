"""Consistent SQLite and evidence backup helpers for recovery operations."""

import hashlib
import json
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy.engine import make_url

from nicegram_crawler.core.exceptions import DatabaseError

MANIFEST_NAME = "manifest.json"
MAX_BACKUP_BYTES = 10 * 1024 * 1024 * 1024


def backup_sqlite_database(database_url: str, backup_dir: Path = Path("backups")) -> Path | None:
    """Create a consistent SQLite snapshot, or return None for absent/non-SQLite databases."""
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        return None
    source_path = Path(url.database)
    if not source_path.is_absolute():
        source_path = Path.cwd() / source_path
    if not source_path.is_file():
        return None

    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
    destination_path = backup_dir / f"nicegram-crawler_{stamp}.db"
    source_uri = f"{source_path.resolve().as_uri()}?mode=ro"
    source = sqlite3.connect(source_uri, uri=True)
    destination = sqlite3.connect(destination_path)
    try:
        source.backup(destination)
    except Exception:
        destination.close()
        source.close()
        destination_path.unlink(missing_ok=True)
        raise
    else:
        destination.close()
        source.close()
    destination_path.chmod(0o600)
    return destination_path


def create_recovery_backup(
    database_url: str,
    *,
    snapshot_dir: Path,
    config_dir: Path,
    backup_dir: Path = Path("backups"),
    retention_count: int = 14,
) -> Path:
    """Create a checksummed archive of the live SQLite DB, immutable evidence, and safe config.

    Only a small allowlist of non-secret configuration values is copied. The `.env` file,
    credentials, and Telegram destination identifiers are never opened or archived.
    """
    if retention_count < 1:
        raise ValueError("retention_count must be positive.")
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        raise DatabaseError(
            "Operational recovery archives currently require a file-backed SQLite DB."
        )

    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
    archive_path = backup_dir / f"nicegram-crawler-recovery-{stamp}.zip"
    with tempfile.TemporaryDirectory(prefix=".recovery-", dir=backup_dir) as temporary:
        staging = Path(temporary)
        staged_db = backup_sqlite_database(database_url, backup_dir=staging)
        if staged_db is None:
            raise DatabaseError("The configured SQLite database file is not available for backup.")
        members: list[tuple[str, Path]] = [("database.sqlite", staged_db)]
        members.extend(_copy_tree(snapshot_dir, staging / "snapshots", "snapshots"))
        safe_config = _safe_configuration(config_dir)
        config_file = staging / "sanitized-config.json"
        config_file.write_text(json.dumps(safe_config, indent=2, sort_keys=True), encoding="utf-8")
        config_file.chmod(0o600)
        members.append(("config/sanitized-config.json", config_file))

        manifest = {
            "format": 1,
            "created_at_utc": datetime.now(UTC).isoformat(),
            "database_engine": "sqlite",
            "secrets_included": False,
            "files": [
                {
                    "path": archive_name,
                    "size_bytes": source.stat().st_size,
                    "sha256": _sha256_file(source),
                }
                for archive_name, source in members
            ],
        }
        try:
            with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for archive_name, source in members:
                    archive.write(source, archive_name)
                archive.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2, sort_keys=True))
            archive_path.chmod(0o600)
            digest = _sha256_file(archive_path)
            checksum_path = archive_path.with_suffix(archive_path.suffix + ".sha256")
            checksum_path.write_text(f"{digest}  {archive_path.name}\n", encoding="ascii")
            checksum_path.chmod(0o600)
        except Exception:
            archive_path.unlink(missing_ok=True)
            archive_path.with_suffix(archive_path.suffix + ".sha256").unlink(missing_ok=True)
            raise

    _prune_recovery_backups(backup_dir, retention_count)
    return archive_path


def verify_recovery_backup(archive_path: Path) -> dict[str, Any]:
    """Validate the archive checksum, member checksums, safe paths, and SQLite integrity."""
    if not archive_path.is_file():
        raise DatabaseError("Recovery archive was not found.")
    checksum_path = archive_path.with_suffix(archive_path.suffix + ".sha256")
    if not checksum_path.is_file():
        raise DatabaseError("Recovery archive checksum sidecar is missing.")
    expected_archive_hash = checksum_path.read_text(encoding="ascii").split(maxsplit=1)[0]
    if _sha256_file(archive_path) != expected_archive_hash:
        raise DatabaseError("Recovery archive checksum does not match.")

    temporary = tempfile.TemporaryDirectory(prefix="nicegram-verify-")
    db_copy = Path(temporary.name) / "database.sqlite"
    try:
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
            if names.count(MANIFEST_NAME) != 1:
                raise DatabaseError("Recovery archive manifest is missing or duplicated.")
            manifest = json.loads(archive.read(MANIFEST_NAME))
            if not isinstance(manifest, dict):
                raise DatabaseError("Recovery archive manifest format is invalid.")
            files = manifest.get("files")
            if (
                manifest.get("format") != 1
                or not isinstance(files, list)
                or manifest.get("secrets_included") is not False
            ):
                raise DatabaseError("Recovery archive manifest format is invalid.")
            expected_names = {MANIFEST_NAME}
            total_size = 0
            has_database = False
            for item in files:
                if not isinstance(item, dict):
                    raise DatabaseError("Recovery archive manifest entry is invalid.")
                name = item.get("path")
                if not isinstance(name, str) or not _allowed_backup_member(name):
                    raise DatabaseError("Recovery archive contains an unsafe file path.")
                expected_names.add(name)
                info = archive.getinfo(name)
                if info.file_size != item.get("size_bytes"):
                    raise DatabaseError("Recovery archive file size does not match its manifest.")
                total_size += info.file_size
                if total_size > MAX_BACKUP_BYTES:
                    raise DatabaseError("Recovery archive exceeds the 10 GiB verification limit.")
                digest = hashlib.sha256()
                is_database = name == "database.sqlite"
                has_database = has_database or is_database
                if is_database:
                    db_copy.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as stream:
                    if is_database:
                        with db_copy.open("wb") as output:
                            while chunk := stream.read(1024 * 1024):
                                digest.update(chunk)
                                output.write(chunk)
                    else:
                        while chunk := stream.read(1024 * 1024):
                            digest.update(chunk)
                if digest.hexdigest() != item.get("sha256"):
                    raise DatabaseError("Recovery archive file checksum does not match.")
            if (
                set(names) != expected_names
                or len(names) != len(expected_names)
                or len(expected_names) != len(files) + 1
                or "database.sqlite" not in expected_names
            ):
                raise DatabaseError("Recovery archive members do not match its manifest.")
    except DatabaseError:
        temporary.cleanup()
        raise
    except (OSError, zipfile.BadZipFile, json.JSONDecodeError, KeyError, ValueError) as exc:
        temporary.cleanup()
        raise DatabaseError("Recovery archive could not be read or validated.") from exc

    if not has_database:
        temporary.cleanup()
        raise DatabaseError("Recovery archive does not contain a database snapshot.")
    try:
        with sqlite3.connect(f"file:{db_copy}?mode=ro", uri=True) as connection:
            result = connection.execute("PRAGMA integrity_check").fetchone()
    except sqlite3.DatabaseError as exc:
        raise DatabaseError("Recovery archive database is not a valid SQLite file.") from exc
    finally:
        temporary.cleanup()
    if result != ("ok",):
        raise DatabaseError("Recovery archive database integrity check failed.")
    return {
        "created_at_utc": manifest.get("created_at_utc"),
        "file_count": len(files),
        "total_size_bytes": total_size,
        "sqlite_integrity": "ok",
        "archive_sha256": expected_archive_hash,
        "secrets_included": manifest.get("secrets_included") is True,
    }


def restore_recovery_backup(archive_path: Path, target_dir: Path) -> Path:
    """Restore into a new or empty isolated directory without overwriting existing files."""
    verification = verify_recovery_backup(archive_path)
    del verification
    target_dir = target_dir.resolve()
    if target_dir.exists() and (not target_dir.is_dir() or any(target_dir.iterdir())):
        raise DatabaseError("Restore target must be a new or empty directory.")
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(archive_path) as archive:
            for member in archive.infolist():
                if member.filename == MANIFEST_NAME:
                    continue
                if not _allowed_backup_member(member.filename):
                    raise DatabaseError("Recovery archive contains an unsafe file path.")
                destination = (target_dir / member.filename).resolve()
                if not destination.is_relative_to(target_dir):
                    raise DatabaseError("Recovery archive path escapes the restore directory.")
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, destination.open("wb") as target:
                    shutil.copyfileobj(source, target)
                destination.chmod(0o600)
        restored_db = target_dir / "database.sqlite"
        with sqlite3.connect(f"file:{restored_db}?mode=ro", uri=True) as connection:
            result = connection.execute("PRAGMA integrity_check").fetchone()
        if result != ("ok",):
            raise DatabaseError("Restored database integrity check failed.")
    except Exception:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise
    return restored_db


def _copy_tree(source_dir: Path, target_dir: Path, archive_prefix: str) -> list[tuple[str, Path]]:
    if not source_dir.exists():
        return []
    if not source_dir.is_dir():
        raise DatabaseError("Evidence snapshot path is not a directory.")
    copied: list[tuple[str, Path]] = []
    for source in sorted(source_dir.rglob("*")):
        if source.is_symlink():
            raise DatabaseError("Evidence snapshot directories must not contain symbolic links.")
        if source.is_file():
            relative = source.relative_to(source_dir)
            destination = target_dir / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            destination.chmod(0o600)
            copied.append((f"{archive_prefix}/{relative.as_posix()}", destination))
    return copied


def _safe_configuration(config_dir: Path) -> dict[str, Any]:
    """Copy only documented public configuration fields, never env or secret values."""
    result: dict[str, Any] = {"secrets_included": False}
    for filename, keys in {
        "crawler.yml": {
            "project": ("name", "owner"),
            "storage": ("snapshot_dir",),
            "logging": ("level", "format"),
            "monitoring": (
                "enabled",
                "platform",
                "max_concurrency",
                "request_timeout_seconds",
                "max_github_pages",
            ),
        },
        "ai.yml": {
            "provider": (
                "provider",
                "model",
                "base_url",
                "request_timeout_seconds",
                "max_retries",
            ),
            "analysis": (
                "require_evidence_for_confirmed_claims",
                "allow_unverified_changelog_claims",
            ),
        },
    }.items():
        path = config_dir / filename
        if not path.is_file():
            continue
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            continue
        sanitized: dict[str, Any] = {}
        for section, allowed in keys.items():
            values = raw.get(section)
            if isinstance(values, dict):
                sanitized[section] = {key: values[key] for key in allowed if key in values}
            elif section == "provider" and isinstance(values, str):
                sanitized[section] = values
        result[filename] = sanitized
    telegram_file = config_dir / "telegram.yml"
    if telegram_file.is_file():
        telegram = yaml.safe_load(telegram_file.read_text(encoding="utf-8")) or {}
        if isinstance(telegram, dict) and "mode" in telegram:
            result["telegram.yml"] = {"mode": telegram["mode"]}
    source_file = config_dir / "sources.yml"
    if source_file.is_file():
        raw_sources = yaml.safe_load(source_file.read_text(encoding="utf-8")) or {}
        rows = raw_sources.get("sources", []) if isinstance(raw_sources, dict) else []
        result["sources.yml"] = [
            {
                key: row[key]
                for key in (
                    "id",
                    "name",
                    "platform",
                    "collector_type",
                    "enabled",
                    "poll_interval_seconds",
                )
                if key in row
            }
            for row in rows
            if isinstance(row, dict)
        ]
    return result


def _safe_archive_path(value: str) -> bool:
    path = Path(value)
    return not path.is_absolute() and ".." not in path.parts and "\\" not in value


def _allowed_backup_member(value: str) -> bool:
    if not _safe_archive_path(value):
        return False
    return value in {"database.sqlite", "config/sanitized-config.json"} or value.startswith(
        "snapshots/"
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _prune_recovery_backups(backup_dir: Path, retention_count: int) -> None:
    archives = sorted(
        backup_dir.glob("nicegram-crawler-recovery-*.zip"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    for archive in archives[retention_count:]:
        archive.unlink(missing_ok=True)
        archive.with_suffix(archive.suffix + ".sha256").unlink(missing_ok=True)
