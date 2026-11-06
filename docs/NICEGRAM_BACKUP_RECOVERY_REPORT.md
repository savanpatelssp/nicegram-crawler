# Nicegram Crawler backup and recovery verification

## Implemented workflow

`nicegram-crawler backup create` makes a private `.zip` recovery archive containing:

- An online SQLite snapshot, including all database and intelligence history.
- The immutable snapshot/evidence file store.
- Sanitized allowlisted configuration fields only.
- A manifest with file lengths and SHA-256 digests, plus a sidecar digest for the archive.

The backup excludes `.env`, provider keys, Telegram bot tokens, Telegram channel IDs, and APK/IPA binaries. It retains the last 14 archives by default. `backup verify` validates archive and member checksums, safe paths, sizes, and `PRAGMA integrity_check`. `backup restore` accepts only a new or empty directory, validates before extraction, rejects path traversal, and verifies SQLite integrity again. The CLI refuses paths under the live `data/` directory.

## Actual recovery drill

On 6 November 2026, the configured database and snapshot store were archived and restored into a temporary isolated directory. Final archive: `backups/nicegram-crawler-recovery-20261106T085602_531855Z.zip`, 24,444,816 bytes, SHA-256 `564223d301a46c7914ac0a52b1476849d0c1cad009a8fcc77ed09d5c45222260`. Verification results:

- Archive manifest entries: **16 files** (database, snapshot/evidence files, sanitized config).
- SQLite integrity: **ok** before and after restore.
- Restored schema revision: `0008_dependency_inventory`.
- Table row counts: **all matched across 21 tables**.
- Restored application data: **343 releases, 12 snapshot rows, 1,216 evidence rows, 217 dependency inventory rows, 2 dependency advisory findings, and 2 release reports**.
- Report workflow state in the final restore: **2 `PENDING_REVIEW` reports**, neither approved.
- Both pending report digests matched their latest submission audit entries; the Android report markdown matched its release document.
- The Android 1.64.0 dependency inventory contains **217 package/version rows** and **2 possible advisory findings**.
- Secret exclusion checks: `.env` token marker and a source URL query-token fixture were absent from archive contents.

The restore drill used a temporary directory and did not overwrite the configured database. Local archives are not encrypted and are not uploaded off-host. Production deployment still needs protected storage and an encrypted off-host copy.
