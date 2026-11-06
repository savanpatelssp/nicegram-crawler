# Source access limitations

Audit date: 2026-11-05.

- `nicegram-assistant-android` as a GitHub repository returns 404 from the public GitHub API. The public main Android `settings.gradle` references a local included build at that path, but its files are absent from the public repository contents listing. The assistant implementation cannot be independently monitored or analyzed from public sources.
- No public standalone Nicegram Android beta APK was verified. Beta access is not assumed to be public just because official pages mention a beta program.
- The Play listing is publicly viewable and robots-allowed for the reviewed URL, but the page is dynamic and no official unauthenticated API for its version code was established. Play is not scraped for a version code.
- GitHub's latest Android release publishes one APK asset. GitHub's release API exposes its digest and size, but manifest version code and signer fingerprint require downloading and inspecting the binary. That download remains opt-in and size-limited.
- GitHub repository Actions metadata returned no workflows at the audit date; this can change. The collector polls rather than assumes the result is permanent.
- Telegram's public preview page is accessible, but `t.me/robots.txt` returned 404 and the preview is not a versioned public API. It is treated as corroborating evidence, polled infrequently, and can be disabled without affecting authoritative GitHub monitoring.
- The official site advertises `use=reference` and `ai-train=no` in `robots.txt`. Collection is for source comparison and reference-based investigation only; model training is outside project scope.
- No third-party APK mirror is configured or used as an authoritative source. Rate limits, source terms, HTML changes, network failures, and GitHub diff-size limits can delay or reduce collected evidence.
