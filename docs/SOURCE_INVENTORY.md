# Nicegram source inventory

Initially reviewed 2026-11-05 and live-verified by the 2026-11-06 crawl against public pages and unauthenticated public GitHub REST endpoints. Source authority is assessed from Nicegram's own site/organization links; accessibility is not evidence that a third party is authoritative.

| Source | Class | What it can establish | Status |
|---|---|---|---|
| [nicegram/Nicegram-Android](https://github.com/nicegram/Nicegram-Android) | A — official authoritative | Android source history, tags, releases, release assets, build/resource/translation changes | Enabled; public REST API returned 200 |
| [Android 1.64.0 wallet Cargo.lock](https://raw.githubusercontent.com/nicegram/Nicegram-Android/1.64.0/TMessagesProj/jni/gram-wallet/Cargo.lock) | A — official source artifact | Exact crates.io package/version inventory for the `gram-wallet` Rust component | Fetched 2026-11-06; 217 package versions stored and checked against OSV; this does not represent all Android dependencies |
| [nicegram/Nicegram-iOS](https://github.com/Nicegram/Nicegram-iOS) | A — official authoritative | iOS source history, tags, releases, and public source changes | Configured; live crawl verified 2.6.6 (729) and comparison with build 727 on 2026-11-06 |
| [Nicegram App Store listing](https://apps.apple.com/us/app/nicegram-dual-telegram-x-ai/id1608870673) | A — official iOS distribution listing | Current listing version, release date/notes, bundle ID, minimum OS, and listing URL | Configured through public lookup API; live metadata verified for 2.6.6 on 2026-11-06; no IPA download path |
| [Nicegram Android releases](https://github.com/nicegram/Nicegram-Android/releases) | A — official authoritative | Tagged stable releases and downloadable APK assets | Enabled through GitHub release API |
| [nicegram.me](https://nicegram.me/) and [download page](https://nicegram.me/download) | A — official authoritative | Product and download information; download page links to Google Play and the official Android GitHub APK | Enabled |
| [Google Play app](https://play.google.com/store/apps/details?id=app.nicegram) | A — official distribution listing | Public app listing for package `app.nicegram`, developer shown as Appvillis, update metadata | Verified, disabled as a collector: no documented public version API and page is dynamic |
| [@nicegramapp](https://t.me/nicegramapp) | B — official indirect | Public Nicegram announcements and a link to `nicegram.me/download` | Public preview is accessible; monitor as corroborating evidence only |
| [@nicegram_apk](https://t.me/nicegram_apk) | B — official indirect | Channel identifies itself as APK versions for `@NicegramApp`; Nicegram FAQ pages also link to it | Public preview is accessible; monitor as corroborating evidence only |
| [nicegram/Wiki](https://github.com/nicegram/Wiki) | B — official indirect | Official user documentation and platform availability descriptions | Verified, not enabled for Android artifact monitoring |
| [nicegram/Nicegram-VR](https://github.com/nicegram/Nicegram-VR) | B — official, adjacent | A public Android-derived Meta Quest client | Not the Nicegram Android phone application; not enabled |
| `github.com/nicegram/nicegram-assistant-android` | D — unverified/inaccessible | No public repository was found; public GitHub page/API returned 404 | Not configured |
| Unofficial APK mirrors | C — third-party corroborating at best | May mirror binaries, but cannot establish release authority or provenance | Not used |

Nicegram's public organization lists Nicegram-Android as its Android client and links the organization's site and Telegram channel. The Android repository is GPL-2.0 and its public contents include app variants, `nicegram-features`, Gradle files, resource trees, and APK helper scripts. The Android REST API currently reports default branch `main`, is not archived, and exposes tags/releases/commits. Its Actions workflow listing is empty at audit time.

The latest verified Android release is tag `1.64.0` (published 2026-11-03). Its GitHub release asset is `app.apk`, 124,687,473 bytes, with GitHub asset digest `sha256:40d3bfd6ec202b7bfe65730a23ae55dcd733bda3515bbc6229008a54a811968`. This is metadata from the official release API, not an independently downloaded and verified local APK. Version code and signing-certificate fingerprint have not been extracted. The official iOS App Store listing reports version `2.6.6`; build `729` is corroborated by the official GitHub release, with minimum iOS `15.0` and note “App stability improvements.” No IPA was downloaded.

OSV exact-version checking of the wallet lockfile produced two advisory matches: `anyhow` 1.0.102 against [RUSTSEC-2026-0190](https://osv.dev/vulnerability/RUSTSEC-2026-0190), and `basic-toml` 0.1.10 against [RUSTSEC-2026-0374](https://osv.dev/vulnerability/RUSTSEC-2026-0374). They remain possible findings until dependency reachability and impact are reviewed; the latter is an unmaintained-package advisory rather than a confirmed vulnerability.

Nicegram's `robots.txt` allows ordinary retrieval of the reviewed public site pages and publishes `Content-Signal: search=yes,ai-train=no,use=reference`. This project does not train models on collected content; provider analysis, when configured, must use pages as source references only. Google's robots policy allowed the reviewed Play listing path. Telegram's `robots.txt` request returned 404; that is not a content API or an affirmative statement about future access policy, so the preview collector is low-frequency and can be disabled independently.

## Assistant build integration

The public Android `settings.gradle` contains `includeBuild('nicegram-assistant-android')` and substitutes several `nicegram:*` modules with local Gradle projects. The top-level public repository contents listing does not include that directory, and the user-named GitHub repository is 404. The evidence establishes a local included-build dependency point, but not the source, ownership, distribution mechanism, or contents of the assistant implementation. No assistant implementation or feature behavior will be inferred from module names.
