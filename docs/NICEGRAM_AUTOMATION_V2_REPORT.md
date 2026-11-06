# Nicegram Crawler automation and intelligence report

Prepared 6 November 2026 from the persisted crawl and official source evidence.

## Automated foundations verified

- Migration `0008_dependency_inventory` is applied to the configured SQLite database. Release metadata, evidence, snapshots, analysis, report, delivery history, and immutable lockfile inventory remain in the same database.
- Crawls automatically create deterministic Release DNA profiles from collected release metadata and evidence references. Missing package/manifest/binary inventories remain unavailable; no Android APK or iOS IPA was downloaded for this task.
- Collection automatically produces conservative feature candidates from explicit release notes and source-path evidence. The three Android candidates associated with 1.64.0 remain `DISCOVERED` / `POSSIBLE`; iOS observations are `UNKNOWN`. Parity is therefore `UNKNOWN`, not “Android-only.”
- `search ask` performs persisted, evidence-linked deterministic retrieval and records each query. Optional `--ai` synthesis is constrained to retrieved IDs, rebinds returned evidence to stored records, and falls back to deterministic results on provider errors. Hybrid ranking and embeddings are not implemented.
- A real OpenRouter-compatible request used the configured `deepseek/deepseek-v4-flash-0731` model. The response passed structured-output and evidence-ID validation. It returned zero claims, which is a valid insufficient-evidence result. Usage recorded: 20,109 prompt tokens, 6,141 completion tokens, and provider-reported cost USD 0.00322224.

## Remaining intelligence gaps

- Release DNA does not yet inventory package permissions, manifests, components, or binaries automatically. APK inspection is available but downloads artifacts; iOS binary inspection remains unavailable.
- Feature detection only covers explicit notes and narrow source signatures. It does not yet reliably detect improvements, removals, or all website/listing announcements, and no claim is auto-confirmed by AI.
- The operator-triggered `security osv-sync VERSION` command inventories crates.io versions from the official Android `gram-wallet/Cargo.lock` and asks OSV about exact package versions. Android 1.64.0 produced 217 inventory rows and two advisory matches, stored as `ADVISORY` / `POSSIBLE` with severity `UNRATED` because OSV supplied no normalized severity. OSV performs the exact-version affected-range matching; returned advisory metadata was checked for the reported package versions. This is not yet a recurring pipeline job and covers one Rust component only: Gradle, the rest of Android, all iOS dependencies, GHSA ingestion, reachability analysis, and remediation tracking remain incomplete. No runtime vulnerability conclusion is made.
- Parity history preserves `UNKNOWN`, but there is no broad automatic feature comparison because supported observations are sparse.
- Search is lexical/deterministic with optional citation-validated AI synthesis; hybrid ranking and embeddings are not implemented.

## Current persisted release intelligence

The latest source crawl stored 343 release records and 1,216 evidence records. The configured database has 21 tables. The bounded Android inventory contains 217 package/version rows and two possible advisories. Release DNA and feature candidates persist across restarts. The latest parity view shows three Android candidates, iOS `UNKNOWN`, classification `UNKNOWN`, and confidence `UNKNOWN`.

See [Android 1.64.0](NICEGRAM_RELEASE_1.64.0_ANDROID.md) and [iOS 2.6.6 (729)](NICEGRAM_RELEASE_2.6.6_729_IOS.md) for report records and source citations.
