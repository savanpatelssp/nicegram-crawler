# Implementation baseline — Phase 1–8

Audit performed 2026-11-05 before Phase 1 implementation.

## Existing state

- The repository is a Python 3.12+ `src/` package with Pydantic v2 settings, YAML validation, SQLite/SQLAlchemy models, an Alembic baseline, a Typer/Rich CLI, and JSON logging helpers.
- The schema already stores sources, crawl records, immutable snapshot metadata, change events, evidence, releases, AI analyses, changelog entries, and notification deliveries.
- Snapshot blobs use streaming SHA-256 content addressing. The change layer compares normalized mappings and binary metadata. Event insertion and delivery records have deduplication constraints; event transitions are validated.
- Crawl AI currently consists of provider protocols, request/usage schemas, investigation-stage protocols, and evidence-linked output validation. No provider adapter or investigator is implemented.
- Telegram currently has safe HTML formatting and a dry-run publisher. Live delivery is explicitly disabled.
- Configuration has no enabled sources. GitHub Actions CI runs tests, Ruff, mypy, and config validation. The scheduled workflow runs only foundation health/config checks; it does not crawl.

## Baseline verification

Using the existing project `.venv` on Python 3.15.2:

- `pytest -q`: 23 passed. One upstream `pytest-asyncio` deprecation warning refers to event-loop policy removal in Python 3.16.
- `ruff check .`: passed.
- `mypy`: passed for 31 package source files.
- `nicegram-crawler config validate`: passed; zero sources configured.
- `nicegram-crawler --help`: passed and showed the Phase 0 command groups.
- Alembic migration was applied and checked earlier in the Phase 0 work; the automated integration test also applies the baseline to a temporary database and checks foreign-key enforcement.

## Gaps relative to the new objective

There are no source collectors, crawler orchestration, HTTP conditional requests, APK inspection, release correlation, persisted evidence service, AI provider adapters, investigation implementation, report generation, or live Telegram Bot API adapter. The current schema needs additional migration revisions for durable GitHub/page observations, report variants, claim-level evidence/confidence, and delivery modes. Production persistence is not configured.

## Implementation strategy

1. Verify the named public sources and document their authority, reachability, and access limits. Enable only official, verified sources.
2. Add bounded, fixture-tested GitHub and website collectors, source normalization, and run orchestration that isolates per-source failures.
3. Add release/artifact and APK inventory capabilities with strict download limits and optional-tool detection; do not claim an official APK route unless verified.
4. Persist raw observations and evidence through new migrations, preserving history and deduplicating unchanged revisions.
5. Implement provider-neutral classification, evidence-backed analysis, release correlation, and Markdown/JSON report generation before connecting any model adapter.
6. Add a real Telegram adapter behind the centralized publisher with dry-run default and delivery idempotency; test only with mocked HTTP.
7. Keep scheduled workflows limited to safe checks until persistent storage is configured. Update CLI, docs, and tests alongside each capability.

The source inventory and any enabled monitoring scope will be based on the source-discovery results, not on inferred or fabricated endpoints.

## Phase 1–8 implementation outcome

The discovery and implementation work above is complete for the local/dev scope. GitHub and website collectors ran successfully against all four enabled public sources in real crawls on 2026-11-05. The first pass established snapshots and stored official releases; later passes exercised conditional collection and surfaced volatile website/repository metadata differences, which were normalized or moved out of event data. Telegram preview audience and reaction counters are excluded from change comparisons. Four exploratory transient events from that calibration were retained and transitioned to `IGNORED`; none of their snapshots or evidence was deleted. The final live pass completed all four sources with zero failures and zero changes. The generated local DB is development history only.

The current AI provider and Telegram mode remain unconfigured. No APK was downloaded, no model request was made, and no Telegram message was sent. The scheduled GitHub Actions workflow remains a validation-only job because production persistence is not configured. See [OPERATIONS.md](OPERATIONS.md) and [ROADMAP.md](ROADMAP.md) for remaining production work.

Automated verification after implementation: 47 tests passed; Ruff and strict mypy passed. Python 3.15's bundled `pytest-asyncio` emits deprecation warnings; CI uses Python 3.12.
