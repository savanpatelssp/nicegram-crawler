# Crawl AI overview

The Crawl AI implementation and its current limits are documented in [CRAWL_AI.md](CRAWL_AI.md) and [CHANGELOG_GENERATION.md](CHANGELOG_GENERATION.md). It includes provider-neutral structured HTTP adapters, deterministic change classification, bounded evidence context, stored analysis/token usage, evidence-reference verification, and four release-report views.

Provider/model configuration is optional. In the local 2026-11-06 verification, the configured OpenRouter-compatible model completed one schema-validated request; it returned zero claims and provider usage was recorded. Secret values are not included here. Evidence references establish traceability but do not replace human or semantic verification; reports preserve confidence and verification status.

Persisted search also supports optional evidence-bound AI synthesis with `nicegram-crawler search ask "Android 1.64.0" --ai`. Retrieval remains deterministic; provider output is validated against the exact retrieved evidence IDs. Only cited claims are displayed, provider-authored evidence descriptions are replaced by stored records, and provider failure leaves the deterministic answer available. The default search command makes no model request.
