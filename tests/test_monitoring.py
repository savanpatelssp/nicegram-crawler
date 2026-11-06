import hashlib
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select

from nicegram_crawler.core.config.settings import SourceConfig
from nicegram_crawler.core.exceptions import SourceError
from nicegram_crawler.database.models import (
    ChangeEventRecord,
    Crawl,
    EvidenceRecord,
    Release,
    ReleaseDNAProfile,
    Snapshot,
    Source,
)
from nicegram_crawler.monitoring import CrawlEngine
from nicegram_crawler.monitoring.apk import (
    cleanup_download,
    download_official_apk,
    get_cached_official_apk,
    inspect_apk,
)
from nicegram_crawler.monitoring.collectors.app_store import AppStoreCollector
from nicegram_crawler.monitoring.collectors.base import CollectedDocument
from nicegram_crawler.monitoring.collectors.github import GitHubCollector
from nicegram_crawler.monitoring.collectors.registry import CollectorRegistry
from nicegram_crawler.monitoring.collectors.website import (
    WebsiteCollector,
    normalize_public_url,
)
from nicegram_crawler.monitoring.engine import _normalize_website_snapshot


def source(**overrides: object) -> SourceConfig:
    values: dict[str, object] = {
        "id": "fixture-source",
        "name": "Fixture source",
        "platform": "android",
        "collector_type": "website",
        "url": "https://example.test/page",
        "enabled": True,
    }
    values.update(overrides)
    return SourceConfig.model_validate(values)


@pytest.mark.asyncio
async def test_app_store_collector_normalizes_public_ios_release_without_ipa() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.host == "itunes.apple.com"
        assert request.url.params["id"] == "1608870673"
        return httpx.Response(
            200,
            headers={"ETag": '"listing-1"'},
            json={
                "resultCount": 1,
                "results": [
                    {
                        "trackId": 1608870673,
                        "bundleId": "me.nicegram",
                        "trackName": "Nicegram",
                        "version": "8.0.0",
                        "currentVersionReleaseDate": "2026-11-01T00:00:00Z",
                        "releaseNotes": "Metadata from the public listing.",
                        "minimumOsVersion": "15.0",
                        "trackViewUrl": "https://apps.apple.com/us/app/nicegram/id1608870673",
                    }
                ],
            },
        )

    config = source(
        id="nicegram-ios-app-store",
        platform="ios",
        collector_type="app_store",
        url="https://apps.apple.com/us/app/nicegram/id1608870673",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        document = await AppStoreCollector(client=client).collect(config)

    assert document.version == "8.0.0"
    assert document.data["bundle_id"] == "me.nicegram"
    assert document.data["minimum_os_version"] == "15.0"
    assert document.data["releases"][0]["tag_name"] == "8.0.0"
    assert document.data["releases"][0]["assets"] == []
    assert document.data["artifact_available"] is False
    assert document.cache
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_app_store_collector_rejects_non_listing_and_oversized_response() -> None:
    invalid = source(collector_type="app_store")
    with pytest.raises(SourceError, match="apps.apple.com listing"):
        await AppStoreCollector().collect(invalid)

    config = source(
        id="nicegram-ios-app-store",
        platform="ios",
        collector_type="app_store",
        url="https://apps.apple.com/us/app/nicegram/id1608870673",
        max_response_bytes=1024,
    )

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": "2048"}, content=b"{}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SourceError, match="configured size limit"):
            await AppStoreCollector(client=client).collect(config)


@pytest.mark.asyncio
async def test_crawl_engine_platform_filter_counts_only_selected_sources(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "crawler.yml").write_text(
        f"project: {{name: Nicegram Crawler, owner: SP NET INC}}\nstorage: "
        f"{{snapshot_dir: {tmp_path / 'snapshots'}, "
        f"database_url: sqlite:///{tmp_path / 'test.db'}}}\n"
        "logging: {level: INFO, format: json}\nmonitoring: {enabled: false, platform: all}\n",
        encoding="utf-8",
    )
    (config / "sources.yml").write_text(
        "sources:\n"
        "  - {id: android, name: Android, platform: android, collector_type: website, "
        "url: https://example.test/android, enabled: true}\n"
        "  - {id: ios, name: iOS, platform: ios, collector_type: app_store, "
        "url: https://apps.apple.com/us/app/nicegram/id1608870673, enabled: true}\n",
        encoding="utf-8",
    )
    (config / "ai.yml").write_text(
        "provider: null\nmodel: null\nbase_url: null\nrequest_timeout_seconds: 30\nmax_retries: 1\n"
        "analysis: {require_evidence_for_confirmed_claims: true, "
        "allow_unverified_changelog_claims: false}\n",
        encoding="utf-8",
    )

    crawler = CrawlEngine(config)
    android = await crawler.run(platform="android")
    ios = await crawler.run(platform="ios")
    all_platforms = await crawler.run()

    assert android.total_sources == 1 and android.skipped == 1
    assert ios.total_sources == 1 and ios.skipped == 1
    assert all_platforms.total_sources == 2 and all_platforms.skipped == 2
    with pytest.raises(ValueError, match="platform must be"):
        await crawler.run(platform="windows")


@pytest.mark.asyncio
async def test_github_collector_reads_repository_release_and_commit_diff() -> None:
    requests: list[str] = []
    next_url = "https://api.github.com/repos/acme/app/branches?per_page=100&page=2"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        path = request.url.path
        if path == "/repos/acme/app":
            return httpx.Response(
                200,
                headers={"ETag": '"repo-1"'},
                json={
                    "full_name": "acme/app",
                    "default_branch": "main",
                    "html_url": "https://github.com/acme/app",
                    "pushed_at": "2026-01-01T00:00:00Z",
                },
            )
        if path.endswith("/branches") and request.url.params.get("page") == "2":
            return httpx.Response(200, json=[{"name": "dev", "commit": {"sha": "b"}}])
        if path.endswith("/branches"):
            return httpx.Response(
                200,
                headers={"Link": f'<{next_url}>; rel="next"'},
                json=[{"name": "main", "commit": {"sha": "a"}, "protected": True}],
            )
        if path.endswith("/tags"):
            return httpx.Response(200, json=[{"name": "v1", "commit": {"sha": "a"}}])
        if path.endswith("/releases"):
            return httpx.Response(
                200,
                json=[
                    {
                        "tag_name": "v1",
                        "name": "Release v1",
                        "body": "New: Bookmark search",
                        "published_at": "2026-01-01T00:00:00Z",
                        "html_url": "https://github.com/acme/app/releases/tag/v1",
                        "assets": [
                            {
                                "name": "app.apk",
                                "size": 2048,
                                "browser_download_url": "https://github.com/acme/app/releases/download/v1/app.apk",
                                "digest": "sha256:" + "1" * 64,
                            }
                        ],
                    }
                ],
            )
        if path.endswith("/commits"):
            return httpx.Response(
                200,
                json=[
                    {
                        "sha": "a" * 40,
                        "html_url": "https://github.com/acme/app/commit/" + "a" * 40,
                        "commit": {
                            "message": "release",
                            "author": {"name": "Author", "date": "2026-01-01T00:00:00Z"},
                        },
                    }
                ],
            )
        if path.endswith("/commits/" + "a" * 40):
            return httpx.Response(
                200,
                json={
                    "sha": "a" * 40,
                    "commit": {"message": "release", "author": {"name": "Author"}},
                    "files": [
                        {
                            "filename": "app/src/Main.kt",
                            "status": "added",
                            "additions": 3,
                            "deletions": 0,
                            "patch": "+class Main",
                        }
                    ],
                },
            )
        raise AssertionError(f"Unexpected GitHub API request: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await GitHubCollector(client=client).collect(
            source(
                id="gh",
                collector_type="github_repository",
                url="https://github.com/acme/app",
            )
        )
    assert result.version == "v1"
    assert [branch["name"] for branch in result.data["branches"]] == ["main", "dev"]
    assert result.data["head_changes"][0]["status"] == "added"
    assert result.data["releases"][0]["assets"][0]["digest"].startswith("sha256:")
    assert result.data["releases"][0]["release_notes"] == "New: Bookmark search"
    assert next_url in requests


@pytest.mark.asyncio
async def test_github_collector_records_bounded_release_comparison() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/acme/app":
            return httpx.Response(200, json={"full_name": "acme/app"})
        if path.endswith("/branches") or path.endswith("/tags") or path.endswith("/commits"):
            return httpx.Response(200, json=[])
        if path.endswith("/releases"):
            return httpx.Response(
                200,
                json=[
                    {
                        "tag_name": "v2",
                        "name": "Release v2",
                        "published_at": "2026-02-01T00:00:00Z",
                    },
                    {
                        "tag_name": "v1",
                        "name": "Release v1",
                        "published_at": "2026-01-01T00:00:00Z",
                    },
                ],
            )
        if path.endswith("/compare/v1...v2"):
            return httpx.Response(
                200,
                json={
                    "status": "ahead",
                    "ahead_by": 1,
                    "total_commits": 1,
                    "commits": [
                        {
                            "sha": "abc",
                            "html_url": "https://github.com/acme/app/commit/abc",
                            "commit": {"message": "Add search"},
                        }
                    ],
                    "files": [
                        {
                            "filename": "src/Search.kt",
                            "status": "added",
                            "additions": 10,
                            "deletions": 0,
                            "changes": 10,
                            "patch": "+New search",
                        }
                    ],
                },
            )
        raise AssertionError(f"Unexpected GitHub API request: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await GitHubCollector(client=client).collect(
            source(id="gh", collector_type="github_repository", url="https://github.com/acme/app")
        )
    comparison = result.data["release_comparison"]
    assert comparison["available"] is True
    assert comparison["base_tag"] == "v1"
    assert comparison["head_tag"] == "v2"
    assert comparison["files"][0]["filename"] == "src/Search.kt"


def test_ios_release_tag_merges_build_and_generates_dna(session) -> None:
    session.add_all(
        [
            Source(
                id="ios-store",
                name="App Store",
                platform="ios",
                collector_type="app_store",
                url="https://apps.apple.com/us/app/nicegram/id1608870673",
                enabled=True,
            ),
            Source(
                id="ios-github",
                name="iOS repository",
                platform="ios",
                collector_type="github_repository",
                url="https://github.com/nicegram/Nicegram-iOS",
                enabled=True,
            ),
        ]
    )
    session.flush()
    session.add(
        Release(
            id="ios-266",
            platform="ios",
            version="2.6.6",
            source_id="ios-store",
            released_at=None,
            source_url="https://apps.apple.com/us/app/nicegram/id1608870673",
            metadata_json={
                "release_notes": "App stability improvements",
                "bundle_id": "app.nicegram",
            },
        )
    )
    session.flush()
    CrawlEngine()._record_releases(
        session,
        source(
            id="ios-github",
            name="iOS repository",
            platform="ios",
            collector_type="github_repository",
            url="https://github.com/nicegram/Nicegram-iOS",
        ),
        {
            "tags": [{"name": "build-729", "sha": "f" * 40}],
            "release_comparison": {
                "available": True,
                "base_tag": "build-727",
                "head_tag": "build-729",
                "compare_url": "https://github.com/nicegram/Nicegram-iOS/compare/build-727...build-729",
                "files": [{"filename": "wallet/ton_connect.rs", "patch": ""}],
            },
            "releases": [
                {
                    "tag_name": "build-729",
                    "name": "Nicegram 2.6.6 (729)",
                    "release_notes": "Build of Nicegram for iOS 2.6.6 (729)",
                    "published_at": "2026-11-05T12:06:47Z",
                    "html_url": "https://github.com/nicegram/Nicegram-iOS/releases/tag/build-729",
                    "assets": [],
                }
            ],
        },
    )
    release = session.get(Release, "ios-266")
    assert release is not None
    assert release.version_code == 729
    assert release.metadata_json["build_number"] == 729
    assert release.metadata_json["release_notes"] == "App stability improvements"
    assert release.metadata_json["source_releases"]["ios-github"]["tag_name"] == "build-729"
    assert session.scalar(select(func.count()).select_from(Release)) == 1
    assert session.scalar(select(func.count()).select_from(ReleaseDNAProfile)) == 1


@pytest.mark.asyncio
async def test_github_collector_reuses_etagged_page_cache() -> None:
    called: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(request.url.path)
        if request.url.path == "/repos/acme/app":
            if request.headers.get("if-none-match") == '"repo"':
                return httpx.Response(304)
            return httpx.Response(200, headers={"ETag": '"repo"'}, json={"full_name": "acme/app"})
        if request.url.path.endswith("/commits"):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        collector = GitHubCollector(client=client)
        config = source(
            id="gh", collector_type="github_repository", url="https://github.com/acme/app"
        )
        first = await collector.collect(config)
        second = await collector.collect(config, {"_cache": first.cache, "data": first.data})
    assert second.data["repository"]["full_name"] == "acme/app"
    assert called.count("/repos/acme/app") == 2


@pytest.mark.asyncio
async def test_github_collector_enforces_stream_and_cache_size_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": "bounded response"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        collector = GitHubCollector(client=client)
        monkeypatch.setattr("nicegram_crawler.monitoring.collectors.github.MAX_JSON_BYTES", 8)
        with pytest.raises(SourceError, match="8 MiB safety limit"):
            await collector._get_json(client, "https://api.github.com/test", {}, {})

        monkeypatch.setattr("nicegram_crawler.monitoring.collectors.github.MAX_JSON_BYTES", 1024)
        monkeypatch.setattr("nicegram_crawler.monitoring.collectors.github.MAX_COLLECTED_BYTES", 8)
        with pytest.raises(SourceError, match="HTTP cache exceeds"):
            await collector._get_json(client, "https://api.github.com/test", {}, {})


@pytest.mark.asyncio
async def test_website_collector_normalizes_and_honors_conditional_requests() -> None:
    calls: list[tuple[str, str | None]] = []
    page = """<html><head><title> Nicegram  </title><meta name="description" content="Public page">
      <link rel="stylesheet" href="/site.css"></head><body><a href="/download#top">Download</a>
      <script src="/app.js"></script><p>Hello   world</p></body></html>"""

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, request.headers.get("if-none-match")))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.headers.get("if-none-match") == '"page-1"':
            return httpx.Response(304)
        return httpx.Response(
            200, headers={"ETag": '"page-1"', "Content-Type": "text/html"}, text=page
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        collector = WebsiteCollector(client=client)
        first = await collector.collect(source())
        second = await collector.collect(source(), {"_cache": first.cache, "data": first.data})
    assert first.data["title"] == "Nicegram"
    assert first.data["text"] == "Download Hello world"
    assert "https://example.test/app.js" in first.data["resources"]
    assert first.data == second.data
    assert calls.count(("/page", '"page-1"')) == 1


@pytest.mark.asyncio
async def test_website_collector_respects_robots_disallow_and_redirect_safety() -> None:
    def blocked(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        raise AssertionError("Disallowed page should not be fetched")

    async with httpx.AsyncClient(transport=httpx.MockTransport(blocked)) as client:
        with pytest.raises(SourceError, match="robots.txt disallows"):
            await WebsiteCollector(client=client).collect(source())

    def redirect(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/private"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(redirect)) as client:
        with pytest.raises(SourceError, match="non-public"):
            await WebsiteCollector(client=client).collect(source())


def test_website_normalizer_drops_ephemeral_telegram_preview_token() -> None:
    assert (
        normalize_public_url("https://telegram.org/dl?tme=volatile#top")
        == "https://telegram.org/dl"
    )


def test_telegram_preview_normalization_ignores_counters_but_keeps_announcements() -> None:
    old_page = {
        "url": "https://t.me/s/nicegram_apk",
        "text": "Nicegram APK 101K subscribers 2 files 77 links "
        "Nicegram 1.64.0 released ❤ 43 1.27K views",
    }
    new_page = {
        "url": "https://t.me/s/nicegram_apk",
        "text": "Nicegram APK 101K subscribers 2 files 77 links "
        "Nicegram 1.64.0 released ❤ 44 1.28K views",
    }
    changed_page = {
        **new_page,
        "text": new_page["text"] + " New announcement: 1.65.0 beta",
    }

    assert _normalize_website_snapshot(old_page) == _normalize_website_snapshot(new_page)
    assert _normalize_website_snapshot(old_page) != _normalize_website_snapshot(changed_page)


def test_apk_inspector_hashes_inventory_and_rejects_traversal(tmp_path: Path) -> None:
    apk = tmp_path / "fixture.apk"
    manifest = (
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
        'package="app.example" android:versionName="1.2" android:versionCode="12">'
        '<uses-permission android:name="android.permission.INTERNET"/></manifest>'
    )
    import zipfile

    with zipfile.ZipFile(apk, "w") as archive:
        archive.writestr("AndroidManifest.xml", manifest)
        archive.writestr("classes.dex", b"dex")
        archive.writestr("res/values/strings.xml", "<resources/>")
        archive.writestr("assets/icon.png", b"png")
        archive.writestr("lib/arm64-v8a/libapp.so", b"so")
    result = inspect_apk(apk, run_optional_tools=False)
    assert result.sha256 == hashlib.sha256(apk.read_bytes()).hexdigest()
    assert (result.package_name, result.version_name, result.version_code) == (
        "app.example",
        "1.2",
        12,
    )
    assert result.dex_files == ("classes.dex",)
    assert result.native_libraries == ("lib/arm64-v8a/libapp.so",)
    assert result.resource_files == ("res/values/strings.xml",)

    bad = tmp_path / "bad.apk"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("../escape", "bad")
    with pytest.raises(SourceError, match="unsafe ZIP"):
        inspect_apk(bad, run_optional_tools=False)


@pytest.mark.asyncio
async def test_official_apk_download_enforces_digest_limit_and_cleanup(tmp_path: Path) -> None:
    payload = b"small fixture apk"
    digest = hashlib.sha256(payload).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        path = await download_official_apk(
            "https://github.com/acme/app/releases/download/v1/app.apk",
            tmp_path,
            max_bytes=4096,
            expected_sha256=digest,
            client=client,
        )
        assert path.read_bytes() == payload
        private_dir = path.parent
        cleanup_download(path)
    assert not private_dir.exists()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SourceError, match="does not match"):
            await download_official_apk(
                "https://github.com/acme/app/releases/download/v1/app.apk",
                tmp_path,
                max_bytes=4096,
                expected_sha256="0" * 64,
                client=client,
            )


@pytest.mark.asyncio
async def test_official_apk_cache_downloads_verified_digest_once(tmp_path: Path) -> None:
    payload = b"verified fixture apk bytes"
    digest = hashlib.sha256(payload).hexdigest()
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(200, content=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        first = await get_cached_official_apk(
            "https://github.com/acme/app/releases/download/v1/app.apk",
            tmp_path / "cache",
            expected_sha256=digest,
            max_bytes=4096,
            client=client,
        )
        second = await get_cached_official_apk(
            "https://github.com/acme/app/releases/download/v1/app.apk",
            tmp_path / "cache",
            expected_sha256=digest,
            max_bytes=4096,
            client=client,
        )
    assert first == second
    assert first.read_bytes() == payload
    assert first.name == f"{digest}.apk"
    assert requests == 1


class _FixtureCollector:
    def __init__(self) -> None:
        self.calls: dict[str, int] = {}

    async def collect(
        self, configured: SourceConfig, previous: dict[str, object] | None = None
    ) -> CollectedDocument:
        if configured.id == "bad-source":
            raise SourceError("Fixture outage")
        count = self.calls.get(configured.id, 0) + 1
        self.calls[configured.id] = count
        value = "initial" if count == 1 else "changed"
        return CollectedDocument(
            data={"title": "Nicegram", "text": value}, mime_type="application/json"
        )


@pytest.mark.asyncio
async def test_engine_persists_baseline_change_evidence_and_isolates_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "crawler.sqlite3"
    config = tmp_path / "config"
    config.mkdir()
    (config / "crawler.yml").write_text(
        f"project: {{name: Nicegram Crawler, owner: SP NET INC}}\nstorage: "
        f"{{snapshot_dir: {tmp_path / 'snapshots'}, database_url: sqlite:///{db_path}}}\n"
        "logging: {level: INFO, format: json}\nmonitoring: {enabled: true, platform: android}\n",
        encoding="utf-8",
    )
    (config / "sources.yml").write_text(
        "sources:\n"
        "  - id: good-source\n    name: Good\n    platform: android\n"
        "    collector_type: website\n    url: https://example.test\n"
        "    enabled: true\n    poll_interval_seconds: 300\n"
        "  - id: bad-source\n    name: Bad\n    platform: android\n"
        "    collector_type: website\n    url: https://example.test/bad\n"
        "    enabled: true\n    poll_interval_seconds: 300\n",
        encoding="utf-8",
    )
    (config / "ai.yml").write_text(
        "provider: null\nmodel: null\nbase_url: null\nrequest_timeout_seconds: 30\nmax_retries: 1\n"
        "analysis: {require_evidence_for_confirmed_claims: true, "
        "allow_unverified_changelog_claims: false}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    from nicegram_crawler.database.models import Base
    from nicegram_crawler.database.session import create_database_engine, create_session_factory

    bootstrap_engine = create_database_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(bootstrap_engine)
    bootstrap_engine.dispose()
    collector = _FixtureCollector()
    registry = CollectorRegistry()
    registry.register("website", collector)
    crawler = CrawlEngine(config, registry=registry, max_concurrency=2)
    first = await crawler.run(force=True)
    second = await crawler.run(force=True)
    third = await crawler.run(force=True)
    scheduled = await crawler.run()
    assert (first.succeeded, first.failed, first.changes) == (1, 1, 0)
    assert (second.succeeded, second.failed, second.changes) == (1, 1, 1)
    assert (third.succeeded, third.failed, third.changes) == (1, 1, 0)
    assert (scheduled.skipped, scheduled.failed) == (1, 1)
    assert first.run_id != second.run_id

    engine = create_database_engine(f"sqlite:///{db_path}")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            assert session.scalar(select(func.count()).select_from(Snapshot)) == 2
            assert session.scalar(select(func.count()).select_from(ChangeEventRecord)) == 1
            assert session.scalar(select(func.count()).select_from(EvidenceRecord)) == 2
            statuses = set(session.scalars(select(Crawl.status)).all())
            assert statuses == {"SUCCEEDED", "CHANGED", "FAILED"}
    finally:
        engine.dispose()
