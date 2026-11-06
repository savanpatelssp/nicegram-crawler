# Nicegram Crawler integration verification

Verification date: 6 November 2026. No message was sent and no APK or IPA was downloaded.

## Public-source collection

An explicit forced crawl of the six configured Android, iOS, website, and public Telegram-page sources completed with **6 succeeded, 0 failed, 0 skipped, 1 changed source**. Android GitHub and iOS GitHub/App Store records, source snapshots, and evidence were persisted. `nicegram-crawler sources health` reads the durable `crawls` history and reports latest success/failure per source.

Official immediate release sources:

- [Android 1.64.0 release](https://github.com/nicegram/Nicegram-Android/releases/tag/1.64.0) and [comparison from 1.62.1](https://github.com/nicegram/Nicegram-Android/compare/1.62.1...1.64.0).
- [iOS App Store listing](https://apps.apple.com/us/app/nicegram-dual-telegram-x-ai/id1608870673), [build 729 release](https://github.com/nicegram/Nicegram-iOS/releases/tag/build-729), and [comparison from build 727](https://github.com/nicegram/Nicegram-iOS/compare/build-727...build-729).

## OpenRouter

The configured OpenRouter-compatible adapter made one real structured analysis request using the configured model `deepseek/deepseek-v4-flash-0731`. Its response validated against the required schema and stored evidence IDs. The model produced zero factual claims. Usage is persisted: 20,109 prompt tokens, 6,141 completion tokens, provider-reported USD 0.00322224. Credentials were not displayed.

## Telegram

- `telegram test` succeeded through `getMe`.
- `telegram test-channel` succeeded for all five configured destinations using `getChat` and `getChatMember`.
- Telegram reported the bot as an administrator with `can_post_messages=true` for each destination.
- The configured publishing mode remains `DRY_RUN`. Both public release reports are `PENDING_REVIEW`, not approved. Their Review Desk notifications are dry-run delivery records. No `sendMessage` request was made.

## Database and review safety

- Configured database: local SQLite, migration `0008_dependency_inventory`, 21 tables.
- Existing release and evidence rows remain in place. New reviewed transitions capture a digest over Markdown and JSON; changed content cannot be approved or publicly delivered against an older review.
- Reviewer names are still local CLI audit labels. There is no authenticated reviewer identity or role enforcement.

## Dependency advisory check

`nicegram-crawler security osv-sync 1.64.0` fetched the official Android `gram-wallet/Cargo.lock`, persisted 217 crates.io package/version records, and queried OSV with exact versions. OSV returned two advisories: `RUSTSEC-2026-0190` for `anyhow` 1.0.102 (OSV lists versions before 1.0.103 as affected), and `RUSTSEC-2026-0374` for `basic-toml` 0.1.10 (unmaintained-package advisory, not a confirmed vulnerability). Both are stored as `ADVISORY` / `POSSIBLE`; OSV supplied no normalized severity, so they are `UNRATED`. This does not establish app-code reachability or impact. Scope is limited to the wallet Cargo lockfile; no APK or IPA was downloaded.

See [backup and recovery verification](NICEGRAM_BACKUP_RECOVERY_REPORT.md) and [production readiness](NICEGRAM_PRODUCTION_READINESS_REPORT.md).
