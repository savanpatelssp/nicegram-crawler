# Monitoring

The monitoring engine reads the validated `config/sources.yml` list, synchronizes source settings to SQLite, enforces each source's poll interval, runs enabled collectors concurrently, and records a shared run ID with one crawl row per attempted source. A source failure is recorded and does not stop unrelated collectors. Use `crawl run --force` for an explicit poll before the configured interval.

Use `--platform android`, `--platform ios`, or `--platform all` to scope a run. The default is `all`; source entries and release records retain their independent platform labels.

## Collectors

- `github_repository` only accepts public `github.com/{owner}/{repo}` URLs and calls `api.github.com`. It records normalized repository fields, up to the configured number of API pages for branches/tags/releases/commits, release APK metadata, the latest head commit's file changes on the baseline pass, and compare changes after the head SHA advances. ETags are reused when available. The default page cap is three pages; any truncation is recorded in snapshot metadata.
- `website` checks `robots.txt`, obeys disallow rules and crawl delay, follows at most five redirects, blocks local/private IP literal redirects, caps HTML response size, and normalizes title, metadata, visible text, links, and selected resource URLs. It sends conditional ETag and Last-Modified headers and reuses cached bodies on 304 responses. It does not fetch every linked asset.
- `app_store` accepts only a configured `apps.apple.com` listing URL with an App Store numeric ID, then calls Apple's fixed public lookup endpoint. It stores the current version, release date, release notes, bundle ID, minimum iOS version, and official listing URL. Responses are size-limited and may use conditional validators. This metadata source does not provide an IPA and the collector never attempts to download one.

The website normalizer strips fragments and a known volatile Telegram preview token from `telegram.org/dl` links. This avoids changing a report when Telegram rotates a preview tracking token. Other query strings are retained.

## Run and inspect

```bash
nicegram-crawler sources list
nicegram-crawler sources validate
nicegram-crawler crawl run --platform android
nicegram-crawler crawl run --platform ios
nicegram-crawler crawl run --platform all
nicegram-crawler crawl status
nicegram-crawler crawl history
nicegram-crawler snapshots list
nicegram-crawler events list
```

The first collected observation is a baseline, not a change. Identical normalized observations create no snapshot or event. Changes create a content-addressed snapshot, a deduplicated event, and evidence records. GitHub events include per-file patches and commit metadata when the API provides them.

## Translation and asset scope

Translation resources are discovered through public Android repository file paths and patches, including `strings.xml` and locale-specific resource directories. The collector preserves filenames and patch text; it does not independently enumerate every locale resource on every branch. Website image, script, stylesheet, icon, preload, and manifest URLs are recorded as links, but their bytes are not recursively crawled.

The GitHub public API endpoint for workflow files is not currently collected by the implementation. At source discovery time, the Android repository workflow endpoint was empty. Google Play is not enabled because the listing does not expose a documented stable unauthenticated version-code endpoint. The public Nicegram iOS repository and App Store listing are configured separately; only App Store release metadata is supported at present, and iOS IPA acquisition and static analysis are not implemented.

## Reliability and safety

HTTP timeouts, concurrency, page limits, response size limits, source poll intervals, and APK download limits are validated configuration. GitHub unauthenticated rate-limit exhaustion is reported as a source failure with reset metadata; a token is optional. Collectors never publish to Telegram. See [source inventory](SOURCE_INVENTORY.md), [GitHub monitoring](GITHUB_MONITORING.md), and [source limitations](SOURCE_ACCESS_LIMITATIONS.md).
