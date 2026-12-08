# Configuration

Non-secret values are in `config/crawler.yml`, `config/sources.yml`, `config/ai.yml`, and `config/telegram.yml`. Run `nicegram-crawler config validate` and `nicegram-crawler sources validate` after edits. YAML is loaded safely and validated with Pydantic.

## Monitoring

`crawler.yml` configures the snapshot directory, database URL, global monitoring enablement, maximum collector concurrency (1–20), HTTP timeout (1–120 seconds), and GitHub pagination cap (1–10 pages). `sources.yml` contains one record per public source: stable ID, display name, platform, collector type, URL, enabled flag, polling interval (5 minutes–7 days), max download bytes (1 KiB–1 GiB), max response bytes (1 KiB–20 MiB), and collector options. The website HTML collector additionally caps each response at 5 MiB.

Only public URLs are accepted. Embedded URL credentials, local hostnames, and non-global literal IP addresses are rejected. The enabled sources are listed in [SOURCE_INVENTORY.md](SOURCE_INVENTORY.md).

## Crawl AI

`ai.yml` selects `openai`, `gemini`, `anthropic`, `openai_compatible`, or `ollama`, a model name, optional provider base URL, request timeout, retry count, and evidence policy. Provider/model values are unset by default. API credentials come from `OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, or `AI_PROVIDER_API_KEY`; local Ollama does not require a key.

## Telegram

`telegram.yml` contains a public `mode` and separate `internal_mode` (both `DRY_RUN` by default), HTML parse mode, retry attempts, and max delay. The bot token and five channel destinations are environment-only: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHANNEL_CRAWLER_ID`, `TELEGRAM_CHANNEL_SYSTEM_LOGS_ID`, `TELEGRAM_CHANNEL_WATCHTOWER_ID`, `TELEGRAM_CHANNEL_INTELLIGENCE_ID`, and `TELEGRAM_CHANNEL_REVIEW_DESK_ID`. Destinations accept a numeric chat ID or `@channel` username. `TELEGRAM_CHANNEL_CHANGELOG_ID` remains a legacy fallback for the public changelog route. If both public destination variables differ, the new `TELEGRAM_CHANNEL_CRAWLER_ID` value wins and a safe warning is issued without printing either ID.

Channel IDs are never included in status output. `nicegram-crawler telegram channels` shows only whether each named destination is configured. Internal live delivery requires `internal_mode: ENABLED` and explicit confirmation in manual commands; public changelog delivery requires `mode: ENABLED`, explicit confirmation, human approval, and a matching approved content hash. Internal activation never enables public publishing.

## Environment

Copy `.env.example` to `.env` for local overrides. `.env` is ignored by Git. Supported variables include provider keys, Telegram credentials, optional `GITHUB_TOKEN`, `DATABASE_URL`, `RUNTIME_ENV`, and `LOG_LEVEL`. No real credentials are present in the project config or tests.
