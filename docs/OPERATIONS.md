# Operations and persistence

## Local setup

Apply migrations before the first crawl. SQLite and the content-addressed snapshot directory persist between local runs:

```bash
nicegram-crawler config validate
nicegram-crawler db migrate
nicegram-crawler db status
nicegram-crawler crawl run
```

Database metadata defaults to `data/nicegram-crawler.db`; snapshot content defaults to `data/snapshots/`. Both are ignored by Git. The ORM retains source, crawl, release, event, evidence, analysis, report, and notification history. Snapshots are immutable, SHA-256 addressed, verified before reading, and not automatically deleted.

Revisions `0004_telegram_review` and `0005_automatic_pipeline` add five-channel delivery/review tracking, durable pipeline runs and jobs, a single-worker lease, and provider-reported AI cost. The integration test upgrades a populated database and verifies existing reports and delivery rows remain intact. `db migrate` makes an online SQLite backup under `backups/` before changing an existing file database; it does not create a backup for a new, in-memory, or non-SQLite database.

Revision `0007_review_content_binding` records a digest of report Markdown and structured report JSON on each new review transition. Approval checks the digest captured at submission, and public delivery checks the digest captured at approval. Editing a submitted or approved report therefore blocks approval or delivery until the current content is reviewed.

`nicegram-crawler security osv-sync VERSION` fetches the official Android wallet `Cargo.lock`, stores crates.io package versions with the lockfile digest, and submits exact package/version queries to OSV. Its scope is only the `gram-wallet` Rust lockfile; it does not cover Android Gradle dependencies, other Android modules, or iOS. Returned records remain `ADVISORY` / `POSSIBLE` until reachability and impact are reviewed. This command makes read-only public HTTP requests and does not download app binaries.

Create an operational recovery archive before changing the database or storage layout:

```bash
nicegram-crawler backup create --retention-count 14
nicegram-crawler backup verify backups/ARCHIVE.zip
nicegram-crawler backup restore backups/ARCHIVE.zip /tmp/nicegram-restore
```

The archive uses SQLite's online backup API, copies the immutable `data/snapshots/` evidence store, and embeds only allowlisted non-secret configuration fields. It excludes `.env`, provider tokens, Telegram destinations, and APK binaries. The JSON manifest records per-file lengths and SHA-256 digests; a sidecar checks the archive itself. Restore validates every checksum and SQLite `integrity_check`, rejects path traversal, and requires a new or empty destination. The CLI refuses restore targets under the application's live `data/` directory. Retention removes old recovery archives and their sidecars after a successful create. Backups are local files, not encrypted or copied off-host; protect their directory and maintain a separate encrypted off-host copy for production.

## Deployment boundary

GitHub Actions runners are ephemeral. The scheduled workflow intentionally runs configuration and health validation only; it does not invoke `crawl run` or the scheduler. A scheduler can run on a persistent single host with SQLite, database, snapshot, and APK-cache paths on durable storage. For multi-host/high-availability operation, select and validate a shared database and object-storage backend before deployment; the lease prevents concurrent workers only when they share the same database.

Snapshots and cached APKs use the local filesystem directly. A durable deployment must back up the database and content-addressed storage together, apply an explicit retention policy, and restore both before starting the worker. A scheduler pointed at a new empty database will create new history; confirm its configured database URL before first start without printing credentials.

## Automatic release-intelligence scheduler

The worker runs the existing source collectors, persists newly detected events/releases, inspects only a new Android APK with a complete official SHA-256 digest, analyzes eligible events, and produces the user-friendly, technical, security, and developer report views. It never installs APKs. The previous APK is compared only when it is already in the digest-verified local cache; the worker will not fetch historical artifacts. Each report includes evidence references and explicit investigation limits.

Apply the migration, then run a single cycle or start the long-running service:

```bash
nicegram-crawler db migrate
nicegram-crawler scheduler run-once
nicegram-crawler scheduler status
nicegram-crawler scheduler retry-failed
nicegram-crawler ai usage
nicegram-crawler scheduler run --interval-seconds 3600 --max-jobs 10
```

Use a service manager such as systemd or launchd for automatic restart and shutdown signaling. SIGTERM requests a graceful stop after the current cycle. Ctrl-C cancels the process; the lease is released and unfinished work is replayed on the next start. The database lease allows one worker at a time. Jobs have stable idempotency keys, an 1800-second job lease, a five-attempt bounded backoff policy, and durable error/status fields. `retry-failed` explicitly resets jobs that exhausted their retry budget. Configure backups before enabling a continuously running service.

Automatic provider analysis requires `provider: openai_compatible`, base URL `https://openrouter.ai/api/v1`, model `deepseek/deepseek-v4-flash-0731`, and `AI_PROVIDER_API_KEY`. The worker does not substitute another model or provider. Structured JSON Schema output is supported by the [OpenRouter model endpoint](https://openrouter.ai/deepseek/deepseek-v4-flash-0731) and [structured-output API](https://openrouter.ai/docs/guides/features/structured-outputs). The request opts into `usage: {include: true}` so OpenRouter returns usage and cost data ([OpenRouter support](https://openrouter.ai/support)). The adapter enforces request timeouts and bounded retries and honors `Retry-After`. Check `ai usage`; live model cost and rate limits depend on the selected provider route, so consult [current OpenRouter pricing](https://openrouter.ai/pricing/) before deployment. Tests use mocks and do not call OpenRouter.

Reports transition to `PENDING_REVIEW`. Automatic internal notifications route lifecycle and report-generation events to `system_logs`, investigations and release/source discoveries to `intelligence`, persisted security findings to `watchtower`, and report/review transitions to `review_desk`. `config/telegram.yml` keeps both `mode: DRY_RUN` and `internal_mode: DRY_RUN` by default. Internal activation is separate from public changelog publishing; the worker never publishes to the public Crawler channel. Human approval and `telegram publish-approved-report REPORT_ID --confirm-live` remain separate.

## Deployment readiness checklist

- Put the database, `data/snapshots/`, and `data/apk-cache/` on persistent storage. Keep the database and content-addressed files in the same backup/restore plan.
- Run `nicegram-crawler db status` and `nicegram-crawler config validate`; verify the database URL and filesystem mounts through the deployment's protected configuration without copying secret values into logs.
- Store `AI_PROVIDER_API_KEY` in the service manager's secret store. Check the selected model's current route price and configure any account spend controls before enabling recurring analysis.
- Configure the Review Desk destination. Keep Telegram at `DRY_RUN` while validating routing, report quality, and the audit trail. Enable Review Desk messages only as a deliberate deployment setting.
- Run `scheduler run-once` in the intended environment and review `scheduler status`, `ai usage`, generated reports, limitations, and delivery rows before starting `scheduler run` under a service manager.
- Verify the service can stop on SIGTERM and restart with queued jobs intact. Test a database-and-snapshot restore before relying on the worker for historical monitoring.
- Keep public changelog publishing on the existing human approval and explicit `--confirm-live` path.

## Run health and history

```bash
nicegram-crawler health
nicegram-crawler crawl status
nicegram-crawler crawl history --limit 100
nicegram-crawler sources list
nicegram-crawler sources health
nicegram-crawler releases list --limit 100
nicegram-crawler snapshots list --limit 100
nicegram-crawler events list --limit 100
```

Collector failures are recorded independently. GitHub rate-limit exhaustion includes the reset epoch in the source error summary. Website requests respect robots rules, bounded response sizes, redirect limits, and configured polling intervals.

`sources health` summarizes persisted crawl history per source: most recent success, most recent failure, latest status, and a derived healthy/degraded/unverified state. Failure details are intentionally omitted from this table to avoid displaying arbitrary remote response text.

The source configuration contains independent Android and iOS entries. `crawl run --platform android|ios|all` scopes manual collection. The App Store adapter collects public listing metadata only. The scheduler stores and reports new iOS release metadata but never requests an IPA. See `MONITORING.md` and `ROADMAP.md` for current platform and intelligence limits.

## Configuration and secrets

Non-secret values live in `config/crawler.yml`, `config/sources.yml`, `config/ai.yml`, and `config/telegram.yml`. Secrets are in environment variables or local ignored `.env`. Do not expose a `.env` file, local database, APK, or private artifact directory in CI artifacts or reports.

## Public changelog review

Manual reports begin at `AI_ANALYZED`; automatic reports are submitted to `PENDING_REVIEW`. Operators review, approve, or reject with a reviewer identity and reason. Approval never sends a public message. Keep `mode: DRY_RUN` unless Review Desk notifications are deliberately enabled; public release delivery always requires a separate `--confirm-live` command. See [TELEGRAM_PUBLISHING.md](TELEGRAM_PUBLISHING.md) for channel connection and validation steps.

## CI

CI runs Ruff, mypy, pytest, and config validation on Python 3.12. The scheduled job is a safe configuration/health check only. It must not be changed to collect or publish until persistent storage and explicit deployment credentials exist.
