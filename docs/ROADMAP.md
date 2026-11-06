# Roadmap

## Implemented in Phase 1–8

- Verified and documented Nicegram Android, site, download page, Play listing, Telegram previews, and assistant repository accessibility.
- Added official GitHub REST and robots-aware website collectors, conditional requests, bounded pagination/timeouts, source-specific schedules, per-source failure handling, snapshots, events, and evidence records.
- Recorded GitHub release/tag/APK metadata and implemented opt-in safe APK download/inventory with optional tool checks.
- Added evidence-linked AI investigation, deterministic classification/context, five provider adapters, persisted token usage, report variants, and JSON output.
- Added centralized Bot API delivery behind dry-run and explicit live-send controls.
- Extended CLI, migrations, tests, and operational docs.

## Remaining before production use

1. Deploy on a persistent production host and add protected encrypted off-host backup storage. Do not crawl from ephemeral Actions without durable SQLite and snapshot storage.
2. Add authenticated reviewer identities and role enforcement. Current evidence validation proves source references exist, not that the interpretation follows from them.
3. Improve release correlation from date-window event grouping to explicit source commit/tag and APK evidence associations. Compare two known versions by source commit, resources, translations, and APK inventory.
4. Add workflow metadata collection and repository file/context fetching beyond patches returned by the compare endpoint.
5. Add Android binary XML/resource/dex diffing and store verified APK inspections historically. Current APK inspection is opt-in and not connected to routine crawling.
6. Add automatic retry of failed Telegram deliveries and repository-health observability.
7. Expand the bounded Android wallet Cargo.lock/OSV exact-version check to Android Gradle and iOS dependency sources, then add reviewed GHSA ingestion and remediation tracking.
8. Verify source policy and publisher/channel setup in the persistent staging environment before production scheduling.

## 2026-11-06 implementation update

- Added separate iOS GitHub and App Store metadata sources, a bounded public listing adapter, platform-scoped crawl commands, and scheduler handling for new iOS releases. IPA acquisition remains unavailable.
- Added additive persisted foundations for Release DNA profiles, feature lifecycle observations, security findings, parity snapshots, deterministic database search, and a hash-bound Cargo.lock dependency inventory; migration `0008_dependency_inventory` is applied.
- Release DNA and changelog generation support both platforms. Metadata and previously stored APK inspection evidence are used when available; missing inventories remain explicit.
- Release collection now auto-generates conservative feature candidates from exact release-note claims and selected Android source paths. These remain `DISCOVERED`/`POSSIBLE`; unknown iOS/parity states are retained.
- Live collection across the six configured public sources succeeded. One real OpenRouter structured call validated and was stored; the model returned zero claims for insufficient evidence.
- Added durable per-source crawl-health output and checksummed local recovery archive/verify/isolated-restore commands. An actual restore matched row counts across all 21 database tables.
- Telegram `getMe`, destination access, membership, and reported post permission were checked for all five channels. The configured mode remains `DRY_RUN`; reports are pending human review and no public message was sent.
- Remaining: recurring pipeline integration for the current OSV command; dependency/advisory coverage beyond the Android wallet lockfile; GHSA ingestion, runtime reachability and remediation tracking; broad feature/parity automation; hybrid search; authenticated reviewer identities/RBAC; protected off-host backups; and deployment on persistent production infrastructure.
