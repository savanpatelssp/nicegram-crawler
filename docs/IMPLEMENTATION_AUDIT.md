# NICEGRAM-CRAWLER implementation audit

Audit date: 2026-11-06. This records the checkout as inspected before the current iOS and intelligence-foundation changes. It distinguishes present code from verified external operation.

## Architecture and working capabilities

The project is a Python 3.12+ `src/` package using Pydantic settings, YAML configuration, Typer/Rich CLI, SQLAlchemy, Alembic, SQLite, and SHA-256-addressed filesystem snapshots. The main flow is public source collection → normalized snapshot → structured comparison → deduplicated event and evidence → optional AI analysis → report/review delivery.

- Android GitHub REST and robots-aware website collectors are integrated with source polling, conditional HTTP requests, response/page limits, per-source failure handling, and immutable snapshots.
- Release rows store Android release, APK URL, digest, and size metadata. APK downloads are restricted to official versioned GitHub assets, bounded, digest-checked, and never installed or executed.
- Event, evidence, release, AI usage, report, workflow, delivery, pipeline run/job, and lease models exist. Migrations `0001`–`0005` are additive and preserve prior history.
- Provider adapters support the existing configured OpenRouter/DeepSeek path as well as other explicit provider configurations. Output validation binds claims to stored evidence IDs. This proves linkage, not interpretation accuracy.
- Four report views, a private Review Desk workflow, append-only review history, separate approval and publishing, centralized routing, and Telegram `DRY_RUN` are implemented.
- A database-backed local scheduler uses idempotent jobs, leases, retries, report generation, and provider-reported usage/cost. SQLite and local files are suitable only for a persistent single-host development deployment.

## Gaps found at audit start

- Monitoring was Android-oriented: no iOS source entries, App Store adapter, or platform-scoped crawl command existed.
- No Release DNA, feature lifecycle, security finding/advisory, parity history, or Intelligence Search tables/services/commands existed.
- Android artifact inventory was narrow and only partly integrated with historical comparisons. IPA collection and analysis were absent.
- Event-to-release correlation was date/source based. AI evidence validation did not semantically verify claims.
- No OSV/GHSA polling, reusable dependency inventory, durable production object store/database, database restore operation, or persistent source-health history existed.
- Automated publication remained correctly separated from human review. Reviewer names were audit labels rather than authenticated identities.

## Data integrity and security

The existing design avoids deleting historical crawl data, constrains event and delivery duplication, and keeps content-addressed snapshot blobs outside SQLite. The production gap is coordinated durable storage and tested backup/restore of both the database and snapshot/artifact files. External content and AI output are untrusted; evidence references do not independently prove claims. No `.env` contents or credential values were read for this audit.

The checkout has no `.git` metadata, so branch history and an authoritative source diff were unavailable. Existing documentation records a historical external crawl, but it was not repeated during this audit. The App Store adapter, provider requests, Telegram connectivity, and publication permissions were not live-tested.

## Baseline verification before changes

- `pytest -q`: 96 passed; 154 Python 3.15 `pytest-asyncio` deprecation warnings.
- `ruff check .`: passed.
- `mypy src/nicegram_crawler`: passed for 50 files.
- `nicegram-crawler config validate`: passed with four enabled Android-oriented sources and `DRY_RUN` Telegram configuration.

## Prioritized implementation sequence and estimate

1. **Independent platform monitoring (1–2 engineering days):** official iOS source inventory, App Store metadata adapter, platform-scoped collection, and platform-specific release reports. Do not fetch protected IPA artifacts.
2. **Evidence and historical profiles (2–3 days):** additive schema, stored Release DNA profiles, and explicit inventory limitations.
3. **Feature/security/parity/search MVP (3–5 days):** evidence-required lifecycle observations and findings, parity snapshots that preserve unknown states, and deterministic search over stored records.
4. **Artifact and advisory depth (4–8 days):** safe Android inventory history, iOS analysis only for legitimately available artifacts, dependency inventory, and public advisory integrations with mocked tests.
5. **Operational readiness (3–5 days):** restore procedures, durable production storage selection, health/source status, delivery retry reconciliation, and review identity controls.
6. **Controlled external validation (operator-dependent):** authorized OpenRouter request, source-policy validation, Telegram permission verification in a private channel, and tested restore. Do not use public posting for validation.

## Readiness assessment

At audit start the system was **DEVELOPMENT READY**, not production ready: local core workflows and tests existed, but iOS and all five requested intelligence subsystems were missing, and production storage, restore, live integrations, and security-review operations were unverified. A passing mocked test suite alone is not production evidence.

## Work started after the audit

This implementation adds independent iOS source configuration and metadata collection, platform-scoped crawls, scheduler handling for both platforms, and additive persistence/CLI foundations for Release DNA, feature observations, security findings, parity snapshots, and deterministic search. Exact final verification and remaining gaps are reported in the implementation response.
