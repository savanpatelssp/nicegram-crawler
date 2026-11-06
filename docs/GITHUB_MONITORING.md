# GitHub monitoring

The enabled Android source is the official public repository `https://github.com/nicegram/Nicegram-Android`. Its unauthenticated REST API was reachable during discovery and in a real crawl on 2026-11-05. The real crawl recorded the latest stable release `1.64.0`, published 2026-11-03, with the official APK URL, byte size, and GitHub-provided SHA-256 digest.

The collector calls the official API for repository metadata, branches, tags, releases, recent commits, and commit/compare details. On its baseline pass it fetches the current head commit detail and file list; when the observed head advances, it requests the compare endpoint from the prior head to the current head. File records retain path, status, additions, deletions, change count, available patch, and source URLs. Commit records retain SHA, message, author, date, and commit page URL. API ETags are reused when available. `GITHUB_TOKEN` is optional and is sent only to `api.github.com`.

The default pagination cap is three API pages per list (up to 300 items per endpoint where GitHub honors `per_page=100`). A truncated endpoint list is recorded in snapshot metadata. The compare endpoint is requested once with `per_page=100`; GitHub may cap returned files or patches for large ranges. The collector does not claim a complete diff if GitHub omits detail. A change to collection diagnostics is not itself a change event.

Rate-limit exhaustion (403 with zero remaining) becomes a recorded source failure with the reset epoch. Retryable 429/5xx responses and secondary limits with `Retry-After` receive bounded retries. Other authorization or API errors are reported without dumping response bodies or credentials.

Release rows retain tag, release URL/date, tag SHA when available, APK asset URL, size, and the GitHub API digest. Later API asset changes are visible in source snapshots/events; release rows preserve their first observed values. The API-provided digest has not been independently verified against a downloaded binary in this workspace.

Gradle and version-catalog changes, Android resources, and translations are visible in changed file paths/patches. `strings.xml` and locale paths are separately citable evidence. The implementation does not fetch every file from every branch or enumerate GitHub Actions workflow files. At discovery time, the public workflows endpoint returned an empty list.
