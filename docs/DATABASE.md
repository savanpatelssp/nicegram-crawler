# Database

SQLite is the local development database. Run `nicegram-crawler db migrate` to apply Alembic revisions and `nicegram-crawler db status` to inspect connectivity and the current revision. `DATABASE_URL` overrides the default `sqlite:///data/nicegram-crawler.db`.

The schema stores source settings, crawl/run history, immutable snapshot metadata, deduplicated change events, evidence, releases and artifact metadata, AI analyses, changelog entries/reports, report workflow audit events, notification deliveries, and durable pipeline jobs. Revision `0006_intelligence_foundation` adds Release DNA profiles, feature observations, security findings, parity snapshots, and stored intelligence queries. Revision `0007_review_content_binding` adds an optional content digest to each review-history row; all new transitions bind to the report version submitted, approved, or published. Revision `0008_dependency_inventory` adds immutable package/version observations tied to the official lockfile digest and release. Revision `0009_notification_object_refs` adds optional pipeline-run and security-finding references to delivery records while preserving existing rows. These changes are additive; existing records and delivery history remain intact. APKs and source body content are not stored inside SQLite. Snapshot files are SHA-256-addressed under `data/snapshots/` and verified by length and digest before being loaded.

Delivery records are scoped by channel, target, notification object, and message part. They retain content SHA-256, status, attempt count, Telegram message ID, error summary, and timestamps. Reviewer transitions include report ID, previous/next workflow state, actor label, reason, and UTC timestamp. Review audit rows are immutable through the ORM.

Migration history:

- `0001_initial`: frozen Phase 0 schema DDL; do not edit after it has been applied.
- `0002_monitoring`: collector type, polling interval/config, crawl run ID, release artifact fields, and changelog report history.
- `0003_report_deliveries`: report-linked delivery records and nullable event linkage for exactly one event or report per delivery.
- `0004_telegram_review`: five-channel delivery settings and append-only report review history.
- `0005_automatic_pipeline`: persistent scheduler runs/jobs/leases and provider cost tracking.
- `0006_intelligence_foundation`: release profiles, feature observations, security findings, parity snapshots, and deterministic search records.
- `0007_review_content_binding`: content binding for new report review workflow transitions.
- `0008_dependency_inventory`: source-hash-bound dependency inventory for public lockfile advisory checks.
- `0009_notification_object_refs`: nullable pipeline-run and security-finding links for durable internal notifications; existing event/report deliveries are preserved.

Application engines enable SQLite foreign-key enforcement. Source or report histories are not automatically deleted. SQLite remains appropriate for the current single-host development and staging environment. A multi-host scheduler or high-availability requirement would require a tested shared database and durable object-storage adapter; neither is configured here.
