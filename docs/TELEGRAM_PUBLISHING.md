# Telegram channels and human review

Every send goes through one `PublicationService` and one `TelegramPublisher`. Collectors do not send messages. `ChannelRouter` resolves named destinations without displaying their IDs. Multi-channel delivery requires the caller to provide an explicit channel list; the application never broadcasts automatically.

## Destinations

Set these environment variables in the ignored local `.env` or the service environment. Do not put destinations or bot tokens in YAML.

| Channel | Variable | Use |
|---|---|---|
| `changelog` | `TELEGRAM_CHANNEL_CRAWLER_ID` | Nicegram Crawler public channel; approved release notes only |
| `system_logs` | `TELEGRAM_CHANNEL_SYSTEM_LOGS_ID` | Execution and infrastructure events |
| `watchtower` | `TELEGRAM_CHANNEL_WATCHTOWER_ID` | Persisted security findings and explicitly flagged security-related file paths |
| `intelligence` | `TELEGRAM_CHANNEL_INTELLIGENCE_ID` | Technical investigation findings |
| `review_desk` | `TELEGRAM_CHANNEL_REVIEW_DESK_ID` | Reports awaiting human review |

`TELEGRAM_BOT_TOKEN` remains the single bot credential. `TELEGRAM_CHANNEL_CHANGELOG_ID` is accepted as a legacy fallback for the public `changelog` route. When both variables are configured with different destinations, `TELEGRAM_CHANNEL_CRAWLER_ID` takes precedence and a warning is emitted without displaying either value. If neither is configured, the route is reported as unconfigured. Destinations must be Telegram chat IDs or `@channel` usernames. CLI status output shows only configured/unconfigured state.

## Safe formatting and delivery

`format_rich_messages` builds Telegram HTML from structured text/tag/link components. It escapes untrusted text, rejects non-HTTP(S) links and credentials in URLs, and splits long messages into valid, independently sized messages without cutting tags or entities. Plain AI strings are treated as text; they are never parsed as trusted HTML. The five channel templates include UTC timestamps, source/evidence attribution, status markers, and an explicit non-affiliation footer.

`config/telegram.yml` keeps public `mode: DRY_RUN` and has a separate `internal_mode: DRY_RUN`. Internal pipeline notifications can only use `internal_mode`; changing it never authorizes the public changelog. Dry-run records intent and makes no Telegram request. Delivery rows include the named channel, target, linked event/report/pipeline run/security finding, content hash, status, attempt count, message ID, and timestamps. Each notification part is idempotent within its channel, destination, object, and notification purpose. Failed deliveries can be retried using the same row; a dry-run row can be upgraded to an internal live attempt without inserting a second row. Telegram `retry_after` and transient failures use the configured bounded retry policy.

The automatic scheduler routes pipeline and crawl lifecycle, job, and report-generation events to `system_logs`; detected releases, source changes, and successful AI investigations to `intelligence`; actual persisted findings and clearly identified security-related file paths to `watchtower`; and report generation, review submission, approval, and rejection to `review_desk`. Ordinary source changes are not treated as security alerts. Internal delivery failures are recorded where possible and do not fail successful crawl or analysis work. In the default `internal_mode: DRY_RUN`, these messages create dry-run records only. An operator must separately set `internal_mode: ENABLED`, configure the bot and destinations, and explicitly confirm manual sends before any internal channel sends live. This still does not approve a report or authorize the public Crawler channel. Keep both modes at `DRY_RUN` for validation and staging.

## Report approval

Generated reports begin at `AI_ANALYZED`. Submission, approval, rejection, and publication are separate steps:

```bash
nicegram-crawler reports submit-review REPORT_ID
nicegram-crawler reports history REPORT_ID
nicegram-crawler reports approve REPORT_ID --reviewer 'Reviewer Name' --reason 'Evidence checked'
nicegram-crawler reports reject REPORT_ID --reviewer 'Reviewer Name' --reason 'Explain the issue'
nicegram-crawler telegram publish-approved-report REPORT_ID
```

`reports submit-review` moves the report to `PENDING_REVIEW` and records a Review Desk delivery. It is a dry-run under the default internal mode. The automatic scheduler submits its reports to the same review status and targets only Review Desk. Approve/reject records the supplied reviewer, reason, timestamp, report ID, transition, and a SHA-256 digest of the current report content in the append-only `report_workflow_events` table, then records a Review Desk decision notification. Approval checks the digest recorded at submission, and public delivery checks the digest recorded at approval. Editing submitted content blocks approval; submitting the changed content again appends a new `PENDING_REVIEW` audit entry with its new digest. Editing approved content blocks publication. Approval never sends a public message. Public delivery requires `workflow_status=APPROVED`; rejected, pending, and evidence-insufficient reports are blocked both by the CLI and the publisher service. A successful live public send transitions the report to `PUBLISHED`. `telegram publish-report` remains as a compatibility command with the same approval gate.

The CLI is intended for trusted operators on a host with protected database access. `--reviewer` is an audit label, not an authentication mechanism; do not expose report-approval commands through an unauthenticated bot or web endpoint.

## CLI checks and internal routing

```bash
nicegram-crawler telegram channels
nicegram-crawler telegram test
nicegram-crawler telegram test-channel review_desk
nicegram-crawler telegram preview review_desk 'Review request' 'Preview only'
nicegram-crawler telegram publish-event EVENT_ID --channel watchtower
```

`telegram test` calls `getMe`. `telegram test-channel CHANNEL` calls `getChat` and `getChatMember` for the configured bot, then reports membership and the returned `can_post_messages` permission when Telegram provides it. These checks are side-effect-free; they do not call `sendMessage`. `telegram preview` renders locally. Event delivery can target one of `system_logs`, `watchtower`, or `intelligence` explicitly; event content cannot enter the public changelog channel.

## Connecting the five channels

1. Create or select the five Telegram channels and add the existing bot to each. Grant posting rights appropriate to each channel; the bot should be an administrator in channels where it must publish.
2. Obtain each channel's numeric chat ID or public `@username` using your Telegram administration tooling. Keep those values out of YAML, screenshots, logs, and source control.
3. Add `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHANNEL_CRAWLER_ID`, and the four other `TELEGRAM_CHANNEL_*_ID` values to the protected environment or local ignored `.env`. The legacy `TELEGRAM_CHANNEL_CHANGELOG_ID` can be used during migration. Merge settings into an existing `.env`; do not overwrite other local values. Keep `config/telegram.yml` at `DRY_RUN`.
4. Run `nicegram-crawler telegram channels`; verify all five rows say configured without displaying the IDs.
5. Run `nicegram-crawler telegram test`, then `nicegram-crawler telegram test-channel NAME` for each channel. These checks verify bot authentication, destination access, membership, and the permission response without sending messages.
6. Use `nicegram-crawler telegram preview NAME TITLE BODY` to inspect formatting. Dry-run publication can validate routing and delivery records without contacting Telegram.
7. Keep both modes at `DRY_RUN` until separately authorized. Manual internal sends require `internal_mode: ENABLED` plus `--confirm-live`; public release sends require `mode: ENABLED` plus explicit confirmation and existing human approval. This implementation did not change either mode or send a message.

For safe dry-run verification without touching existing releases or reports, run the isolated pipeline tests and render a local preview:

```bash
python -m pytest tests/test_notification_dispatch.py tests/test_orchestration.py
nicegram-crawler telegram preview system_logs 'Pipeline completed' 'Dry-run preview only'
```

The pipeline tests use temporary databases and fixture crawlers. A real `scheduler run-once` uses its configured database, source list, and snapshot directory, so run it only with an isolated test configuration when validating a deployment.

No real Telegram messages are sent by the test suite. Token values and destination IDs are not printed in command output or delivery errors.
