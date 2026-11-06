"""SQLite backup helper tests use disposable files only."""

import sqlite3
import zipfile
from pathlib import Path

import pytest

from nicegram_crawler.core.exceptions import DatabaseError
from nicegram_crawler.database.backup import (
    backup_sqlite_database,
    create_recovery_backup,
    restore_recovery_backup,
    verify_recovery_backup,
)


def test_sqlite_backup_is_consistent_private_and_readable(tmp_path: Path) -> None:
    source_path = tmp_path / "source.db"
    with sqlite3.connect(source_path) as connection:
        connection.execute("CREATE TABLE fixture (value TEXT NOT NULL)")
        connection.execute("INSERT INTO fixture VALUES ('preserve-me')")

    backup_path = backup_sqlite_database(
        f"sqlite:///{source_path}", backup_dir=tmp_path / "backups"
    )

    assert backup_path is not None
    assert backup_path.is_file()
    assert backup_path.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(backup_path) as connection:
        assert connection.execute("SELECT value FROM fixture").fetchone() == ("preserve-me",)


def test_backup_skips_missing_memory_and_non_sqlite_databases(tmp_path: Path) -> None:
    assert backup_sqlite_database(f"sqlite:///{tmp_path / 'missing.db'}", tmp_path) is None
    assert backup_sqlite_database("sqlite:///:memory:", tmp_path) is None
    assert backup_sqlite_database("postgresql://example.invalid/db", tmp_path) is None


def test_recovery_archive_verifies_and_restores_in_isolation(tmp_path: Path) -> None:
    source_path = tmp_path / "source.db"
    with sqlite3.connect(source_path) as connection:
        connection.execute("CREATE TABLE releases (version TEXT NOT NULL)")
        connection.execute("INSERT INTO releases VALUES ('1.64.0')")
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    (snapshots / "proof.json").write_text('{"evidence": true}', encoding="utf-8")
    config = tmp_path / "config"
    config.mkdir()
    (config / "crawler.yml").write_text(
        "project:\n  name: Example\n  owner: Team\nstorage:\n  database_url: sqlite:///private.db\n"
        "logging:\n  level: INFO\nmonitoring:\n  enabled: true\n",
        encoding="utf-8",
    )
    (config / "sources.yml").write_text(
        "sources:\n  - id: official\n    name: Official\n    platform: android\n"
        "    collector_type: github_repository\n    enabled: true\n"
        "    url: https://example.test/repo?token=must-not-be-included\n",
        encoding="utf-8",
    )
    (config / "telegram.yml").write_text(
        "mode: DRY_RUN\nchannel_id: -10099999\n", encoding="utf-8"
    )
    (tmp_path / ".env").write_text("TELEGRAM_BOT_TOKEN=never-archive-this", encoding="utf-8")

    archive = create_recovery_backup(
        f"sqlite:///{source_path}",
        snapshot_dir=snapshots,
        config_dir=config,
        backup_dir=tmp_path / "backups",
    )
    result = verify_recovery_backup(archive)
    assert result["sqlite_integrity"] == "ok"
    assert result["secrets_included"] is False
    with zipfile.ZipFile(archive) as zipped:
        names = set(zipped.namelist())
        contents = b"".join(zipped.read(name) for name in names if name != "manifest.json")
    assert "snapshots/proof.json" in names
    assert b"never-archive-this" not in contents
    assert b"must-not-be-included" not in contents
    assert b"TELEGRAM_BOT_TOKEN" not in contents
    assert b"sqlite:///private.db" not in contents
    assert b"-10099999" not in contents
    assert b"DRY_RUN" in contents

    restored_db = restore_recovery_backup(archive, tmp_path / "restored")
    with sqlite3.connect(restored_db) as connection:
        assert connection.execute("SELECT version FROM releases").fetchone() == ("1.64.0",)
    assert (tmp_path / "restored" / "snapshots" / "proof.json").read_text() == (
        '{"evidence": true}'
    )


def test_recovery_restore_refuses_nonempty_target_and_detects_tampering(tmp_path: Path) -> None:
    source_path = tmp_path / "source.db"
    with sqlite3.connect(source_path) as connection:
        connection.execute("CREATE TABLE fixture (value TEXT)")
    archive = create_recovery_backup(
        f"sqlite:///{source_path}",
        snapshot_dir=tmp_path / "absent-snapshots",
        config_dir=tmp_path / "absent-config",
        backup_dir=tmp_path / "backups",
    )
    target = tmp_path / "existing"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(DatabaseError, match="new or empty"):
        restore_recovery_backup(archive, target)

    archive.write_bytes(archive.read_bytes() + b"tamper")
    with pytest.raises(DatabaseError, match="checksum"):
        verify_recovery_backup(archive)
