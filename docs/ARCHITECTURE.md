# Architecture

```text
public source
  → registered collector
  → normalized observation
  → immutable content-addressed snapshot
  → structured comparison
  → deduplicated event + evidence records
  → optional Crawl AI analysis
  → release report / one centralized Telegram publisher
```

The collector registry maps validated `collector_type` values to GitHub, website, or Apple App Store metadata adapters. Android and iOS sources are configured independently and can be collected with `crawl run --platform android|ios|all`. The crawl engine syncs configuration to the `sources` table, applies poll intervals and a configurable concurrency limit, creates per-source crawl history under a shared run ID, and isolates failures. Collectors never call Telegram. The App Store adapter records public listing and release metadata only; it does not obtain IPA files.

Snapshots contain normalized source data and cached response bodies/ETags. The filesystem object is addressed by SHA-256; snapshot metadata and event/evidence relationships are stored in SQLite. The engine compares normalized data, writes no duplicate snapshot when content is unchanged, creates one event for an actual delta, and persists citations for prior/current snapshots plus GitHub file diffs and commit metadata.

The schema is versioned through Alembic. Revision 0001 freezes the Phase 0 schema; 0002 adds source polling, run IDs, release artifact metadata, and report history; 0003 enables report-linked notification delivery. Database history and filesystem blobs are separate. A metadata commit failure can leave an unreferenced content blob; no automatic garbage collector currently removes blobs.

Crawl AI providers use async JSON HTTP adapters. The investigator supplies event context and stored evidence, validates structured claims, checks evidence references, and stores provider/model/token metadata. Evidence linkage does not replace independent human or semantic verification.

`ChannelRouter` maps five named destinations from environment-only settings. `PublicationService` is the single publisher entry point, scopes idempotency by channel and target, and records attempt/delivery metadata. Public changelog sends are blocked unless the report has passed the human approval workflow. Review transitions are stored in an append-only audit table. `DRY_RUN` is the default; a real Bot API send requires configured `ENABLED` mode and an explicit CLI confirmation flag.

Local SQLite and filesystem storage persist between local invocations. They are not production persistence. Scheduled GitHub Actions stays validation-only because its runner filesystem is ephemeral and this project has no external persistent backend configured.
