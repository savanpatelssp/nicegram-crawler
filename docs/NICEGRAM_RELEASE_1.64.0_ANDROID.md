# Nicegram Android 1.64.0

Stored report: `652661ca-df51-4381-8a3c-e186dcc0d96c` (`PENDING_REVIEW`, unapproved).

## Verified release metadata

- **Version:** 1.64.0
- **Release date:** 3 November 2026, 12:18:58 UTC
- **Official release notes:** “Nicegram Release 1.64.0.” No detailed feature, fix, or security notes are published there.
- **Previous verified release:** 1.62.1, released 15 October 2026, 13:12:43 UTC.
- **Official release:** [https://github.com/nicegram/Nicegram-Android/releases/tag/1.64.0](https://github.com/nicegram/Nicegram-Android/releases/tag/1.64.0)
- **Official source comparison:** [https://github.com/nicegram/Nicegram-Android/releases/tag/1.62.1 → 1.64.0](https://github.com/nicegram/Nicegram-Android/compare/1.62.1...1.64.0)

## Changes supported by the source comparison

GitHub’s comparison reports one commit ahead (`3af14b447cf9ab8e8a112e9f0263d1d1329998db`, “release 1.64.0”). The collected comparison includes these source-level changes:

- New native wallet-engine and Gram Wallet bridge sources, including TON Connect code.
- New Prisma native library and syntax-highlighting components.
- `audio.c` adds RNNoise integration and changes audio encoder configuration.
- Build files add the `nv-websocket-client` 2.14 dependency and wire in the new native components.

These observations describe repository files. They do not establish which capabilities are exposed in the shipped app or how they behave. The official release note does not describe them as user-facing additions.

## Artifact metadata

- **Official APK asset:** [https://github.com/nicegram/Nicegram-Android/releases/download/1.64.0/app.apk](https://github.com/nicegram/Nicegram-Android/releases/download/1.64.0/app.apk)
- **Size reported by GitHub:** 124,687,473 bytes
- **SHA-256 reported by GitHub:** `40d3bfd6ec202b7bfe65730a23ae55dcd733bda3515bbc622900a8e54a811968`
- **Verification:** GitHub release metadata only. The APK was not downloaded, so its digest was not independently recomputed.

## Security and cross-platform context

The official release notes do not identify a security fix. A separate exact-version OSV check of the publicly available `gram-wallet/Cargo.lock` found two advisory matches. This lockfile covers only that Rust wallet component, not all Android or iOS dependencies, and the check does not establish whether either dependency is reachable in shipped app code:

- `anyhow` 1.0.102 matched [RUSTSEC-2026-0190](https://osv.dev/vulnerability/RUSTSEC-2026-0190), an unsoundness advisory. OSV lists versions before 1.0.103 as affected. This is a possible dependency exposure pending reachability and impact review.
- `basic-toml` 0.1.10 matched [RUSTSEC-2026-0374](https://osv.dev/vulnerability/RUSTSEC-2026-0374), an unmaintained-package advisory. This is a maintenance concern, not a confirmed vulnerability; OSV does not list a fixed version.

OSV supplied no normalized severity label for either item; the stored severity is `UNRATED`, which does not mean there is no risk.

The captured [official wallet Cargo.lock](https://raw.githubusercontent.com/nicegram/Nicegram-Android/1.64.0/TMessagesProj/jni/gram-wallet/Cargo.lock) had SHA-256 `18d799b1ba71ecd615706c262de533b260b6f5279f285b7316e192ed0351ab1b`. The package/version inventory, advisory identifiers, and evidence links are stored with the release; raw OSV response bodies are not retained. OSV's exact-version query returned these packages as matches, and the advisory metadata lists the ranges described above. These findings are separate from the official release notes and do not establish a security fix or user-visible impact in 1.64.0. The contemporaneous iOS 2.6.6 listing says “App stability improvements”; the available evidence does not establish feature parity or a shared cross-platform change.

## Confidence and limitations

- **High confidence:** release date, release title, release URL, APK metadata, and the recorded GitHub comparison.
- **Moderate confidence:** source-level description of changed files.
- **Unverified:** user-visible behavior, the complete set of changes beyond the collector’s bounded comparison evidence, binary contents, bug-fix details, and security impact.
- No APK was downloaded or executed.

## Telegram-ready draft

```html
<b>📣 RELEASE UPDATE</b>

ℹ️ INFO · 2026-11-03 12:18 UTC
<b>Nicegram Android 1.64.0</b>

Released 3 Nov 2026. Official release text: ‘Nicegram Release 1.64.0.’
Compared with 1.62.1, the GitHub source diff adds wallet-engine / Gram Wallet and TON Connect integration code, Prisma syntax-highlighting components, and RNNoise audio-processing code. These are source-level changes; the release notes do not confirm specific user-visible features or fixes.
The official notes do not identify a security fix. A separate check limited to the public wallet Cargo.lock matched two OSV advisories; dependency reachability and app impact are unverified. APK: 124.7 MB; GitHub metadata lists SHA-256.

Confidence: <b>High for release metadata; limited for user impact</b>
Source: <a href="https://github.com/nicegram/Nicegram-Android/compare/1.62.1...1.64.0">https://github.com/nicegram/Nicegram-Android/compare/1.62.1...1.64.0</a>
Evidence: <code>Official GitHub release, Official source comparison</code>

━━━━━━━━━━━━━━━━━━━━
Evidence-driven Release Intelligence
⚡ Powered by SP NET INC.
Independent project · Not affiliated with Nicegram
━━━━━━━━━━━━━━━━━━━━
```

This draft is prepared for review. It has not been sent.
