# Android distribution

## Verified public routes

1. **Stable source and APK:** the official `nicegram/Nicegram-Android` GitHub repository publishes tagged releases. The latest at the 2026-11-05 discovery was `1.64.0`, with a tag-specific official asset at `https://github.com/nicegram/Nicegram-Android/releases/download/1.64.0/app.apk`. The release API supplies asset size and a SHA-256 digest. The project also confirmed these values in a live collector run.
2. **Google Play:** Nicegram's official download page links the public `app.nicegram` listing. The Play page is dynamic and no documented stable unauthenticated version-code API was established, so Play is not an enabled version-code collector.
3. **APK announcements:** the public Telegram APK preview is linked from official Nicegram FAQ content and identifies itself as APK releases for `@NicegramApp`. It is corroborating announcement evidence; the GitHub tagged asset is the authoritative binary source.

No separate public beta APK route was verified. A beta program reference does not establish a public download URL. No authenticated resources or third-party APK mirrors are used.

## Fields and confidence

- Version name: observed GitHub release tag.
- Version code: unknown until APK inspection tools read the manifest.
- APK size and SHA-256: release API metadata; compare the independently downloaded artifact against the digest before treating it as verified locally.
- Signing certificate: unknown until `apksigner` succeeds and reports the certificate fingerprint.
- Artifact replacement: source snapshots compare tag-specific URL, size, and digest. A digest change under the same tag appears as a source event. Release rows preserve their first observed metadata.

The 1.64.0 asset is 124,687,473 bytes. The 256 MiB default download ceiling is configurable. APK download is an explicit operator command; normal source crawls do not download the binary. This workspace has not inspected the APK, so its version code and signing fingerprint remain unknown.
