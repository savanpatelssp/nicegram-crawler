# Nicegram Crawler

Nicegram Crawler monitors verified public Nicegram sources across Android and iOS, preserves observations, detects changes, and prepares evidence-linked investigations and release reports. It does not access private resources or publish directly from a collector.

The implemented flow is **public source → collector → normalized observation → immutable snapshot → structured comparison → deduplicated event and evidence → optional Crawl AI → centralized Telegram publisher**. GitHub and public HTML collection work without AI or Telegram credentials. AI and live Telegram operations require explicit configuration.

## Current capability

- Official Nicegram Android GitHub repository: repository metadata, branches, tags, releases, APK asset metadata, recent commits, changed files and patches, conditional requests, pagination, and rate-limit handling.
- Official Nicegram iOS GitHub releases and public Apple App Store metadata, including marketing version, build number when available, release notes, minimum OS version, and official artifact metadata.
- Official public website and download page: robots-aware HTML normalization, page metadata, links, JavaScript/CSS/resource URLs, and conditional requests.
- Officially linked public Telegram APK preview: low-frequency corroborating HTML observation; it is not treated as a versioned API.
- APK inspection: opt-in, size-limited official GitHub release download, SHA-256 verification, safe ZIP inventory, text manifest parsing, and optional Android SDK signer/manifest tools.
- Crawl AI adapters: OpenAI, Gemini, Anthropic, OpenAI-compatible, and Ollama HTTP APIs; structured outputs are validated and rebound to stored evidence.
- Report generation: Markdown views for user, technical, security, and developer audiences, plus JSON. Only evidence-linked claims enter report output.
- Automatic release intelligence: restart-safe scheduler, durable idempotent jobs, SHA-256-verified APK cache and inventory comparison, provider cost accounting, and Review Desk-only notifications.
- Telegram Bot API: centralized routing, retry handling, delivery history, deduplication, and dry-run by default. Public channel delivery remains a separate human-approved command.
- Recovery archives: online SQLite snapshots, immutable evidence files, sanitized non-secret configuration, checksums, retention, verification, and isolated restore.

APK inspection is bounded by the source's configured maximum, verifies the official GitHub digest, inventories the manifest and packaged files, and does not install or execute the APK. The worker only downloads a new release artifact when its official URL and complete SHA-256 digest are stored. A previous APK is compared only when already present in the verified local cache.

## Install and first run

Requires Python 3.12 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
cp .env.example .env
nicegram-crawler --help
nicegram-crawler config validate
nicegram-crawler db migrate
nicegram-crawler health
```

Run one crawl across enabled sources:

```bash
nicegram-crawler sources list
nicegram-crawler sources validate
nicegram-crawler sources health
nicegram-crawler crawl run
nicegram-crawler crawl status
nicegram-crawler crawl history
nicegram-crawler events list
nicegram-crawler releases list
```

The first successful crawl establishes a baseline and emits no change event. Later changes create immutable snapshots and evidence records. Source schedules are enforced per URL; `crawl run --force` bypasses the interval for an explicit collection.

## Crawl AI and reports

Automatic release intelligence requires the exact OpenRouter-compatible configuration already set in `config/ai.yml` (`deepseek/deepseek-v4-flash-0731`) and `AI_PROVIDER_API_KEY`. It has no model fallback. Costs are persisted when OpenRouter returns them and can be inspected with `nicegram-crawler ai usage`.

Run one pipeline cycle, or keep a scheduler process running on a host with persistent database and snapshot storage:

```bash
nicegram-crawler db migrate
nicegram-crawler scheduler run-once
nicegram-crawler scheduler status
nicegram-crawler ai usage
nicegram-crawler scheduler run --interval-seconds 3600
```

The scheduler deduplicates events and jobs, retries transient work with bounded backoff, recovers expired leases, and records run/job status. New Android release APKs are inspected and compared with a prior APK only if that prior file is already in the verified cache. Reports contain user-friendly, technical, security, and developer views with evidence IDs and investigation limitations.

The pipeline routes lifecycle and report-generation notices to `system_logs`, releases, source changes, and completed investigations to `intelligence`, persisted security findings to `watchtower`, and report/review decisions to `review_desk`. `mode: DRY_RUN` controls public changelog publishing; the separate `internal_mode: DRY_RUN` controls internal notices. Neither mode sends Telegram messages by default, and enabling internal delivery never authorizes public release publication. The worker never publishes a public release changelog. Human approval and `nicegram-crawler telegram publish-approved-report REPORT_ID --confirm-live` remain separate. New review transitions are bound to the report content digest; editing submitted or approved content invalidates that transition.

The manual event and changelog commands remain available:

```bash
nicegram-crawler ai analyze EVENT_ID
nicegram-crawler ai changelog 1.64.0 --view user-friendly
nicegram-crawler ai changelog 1.64.0 --view technical --output report.md
nicegram-crawler ai changelog 1.64.0 --json --output report.json
```

Reports distinguish evidence linkage from independent verification. A dependency/build update alone cannot confirm a user-facing feature. See [Crawl AI](docs/CRAWL_AI.md), [automatic pipeline operations](docs/OPERATIONS.md), and [changelog generation](docs/CHANGELOG_GENERATION.md).

Search stored history without provider calls by default; `--ai` enables optional citation-validated synthesis over the retrieved records:

```bash
nicegram-crawler search ask "Android 1.64.0"
nicegram-crawler search ask "Android 1.64.0" --ai
```

Run the bounded Android wallet dependency check:

```bash
nicegram-crawler security osv-sync 1.64.0
nicegram-crawler security advisories
```

This inventories only crates.io versions from the official `gram-wallet/Cargo.lock` and checks exact versions with OSV. Matches are recorded as possible advisories; this is not complete Android/iOS dependency coverage and does not prove app-code reachability.

Verified release reports for Android 1.64.0 and iOS 2.6.6 (729) are in [`docs/`](docs/). Their Telegram drafts remain unapproved and unsent.

## APK inspection and Telegram

APK downloads are restricted to versioned GitHub release asset URLs, capped at 256 MiB by default, and verified against the supplied official SHA-256 when available. The command removes its temporary download after inspection:

```bash
nicegram-crawler apk download \
  'https://github.com/nicegram/Nicegram-Android/releases/download/1.64.0/app.apk' \
  --sha256 40d3bfd6ec202b7bfe65730a23ae55dcd733bda3515bbc6229008a54a811968
```

Telegram defaults to `DRY_RUN` for both public publishing and internal notifications. `TELEGRAM_BOT_TOKEN` and the five named channel destination variables belong in the environment. Public release reports must pass through the local human review workflow before the separate `telegram publish-approved-report` command can send them; a live public delivery also requires `mode: ENABLED`, `--confirm-live`, and a matching approval digest. Internal delivery has separate `internal_mode` configuration and cannot authorize public posts. See [APK analysis](docs/APK_ANALYSIS_STRATEGY.md) and [Telegram publishing](docs/TELEGRAM_PUBLISHING.md) for channel setup and review commands.

Create and verify recovery archives; restore only into a new isolated directory:

```bash
nicegram-crawler backup create
nicegram-crawler backup verify backups/ARCHIVE.zip
nicegram-crawler backup restore backups/ARCHIVE.zip /tmp/nicegram-restore
```

## Storage and scheduling

SQLite and `data/snapshots/` persist across local process runs. A single scheduler process is protected by a database lease; `db migrate` creates a private SQLite backup before applying migrations. GitHub-hosted Actions runners are ephemeral, so the scheduled workflow intentionally validates the foundation and configuration without crawling. A deployed scheduler needs persistent database, snapshot, and APK-cache storage plus scheduled recovery archives and restore drills. See [operations](docs/OPERATIONS.md).

## Development and documentation

```bash
.venv/bin/ruff check .
.venv/bin/mypy
.venv/bin/pytest -q
```

Tests use HTTP fixtures and mocks; they need no API keys and never send Telegram messages. The full source, security, operations, architecture, and implementation details are in [`docs/`](docs/).
