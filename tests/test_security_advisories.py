import asyncio
import json

import httpx
import pytest
from sqlalchemy import select

from nicegram_crawler.core.exceptions import CrawlerError
from nicegram_crawler.database.models import DependencyInventory, Release, SecurityFinding
from nicegram_crawler.intelligence.security_advisories import (
    _normalize_severity,
    parse_crates_io_lockfile,
    sync_android_cargo_lockfile,
)

LOCKFILE = b"""version = 3

[[package]]
name = "alpha"
version = "1.2.3"
source = "registry+https://github.com/rust-lang/crates.io-index"

[[package]]
name = "beta"
version = "2.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"

[[package]]
name = "private-source"
version = "1.0.0"
source = "git+https://example.invalid/private#abc"
"""


def test_lockfile_parser_keeps_crates_io_packages_only() -> None:
    packages = parse_crates_io_lockfile(LOCKFILE)

    assert [(package.name, package.version) for package in packages] == [
        ("alpha", "1.2.3"),
        ("beta", "2.0.0"),
    ]


def test_osv_severity_is_normalized_without_labeling_missing_scores_as_informational() -> None:
    assert _normalize_severity({}) == "UNRATED"
    assert _normalize_severity({"database_specific": {"severity": "MODERATE"}}) == "MEDIUM"


def test_osv_sync_persists_exact_inventory_and_potential_findings_idempotently(session) -> None:
    session.add(
        Release(
            platform="android",
            version="1.64.0",
            source_url="https://github.com/nicegram/Nicegram-Android/releases/tag/1.64.0",
            metadata_json={},
        )
    )
    session.flush()
    seen_queries: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert request.url.host == "raw.githubusercontent.com"
            return httpx.Response(200, content=LOCKFILE)
        assert request.url.host == "api.osv.dev"
        payload = json.loads(request.content)
        queries = payload["queries"]
        seen_queries.extend(queries)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "vulns": [
                            {
                                "id": "RUSTSEC-2025-0001",
                                "database_specific": {"severity": "HIGH"},
                            }
                        ]
                    },
                    {"vulns": [{"id": "RUSTSEC-2025-0002"}]},
                ]
            },
        )

    async def run_sync() -> tuple[object, object]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            first = await sync_android_cargo_lockfile(session, version="1.64.0", client=client)
            second = await sync_android_cargo_lockfile(session, version="1.64.0", client=client)
            return first, second

    first, second = asyncio.run(run_sync())

    assert first.packages_seen == 2
    assert first.inventory_created == 2
    assert first.advisories_matched == 2
    assert first.findings_created == 2
    assert second.inventory_created == 0
    assert second.findings_created == 0
    assert len(seen_queries) == 4
    assert seen_queries[0] == {
        "package": {"ecosystem": "crates.io", "name": "alpha"},
        "version": "1.2.3",
    }
    assert len(session.scalars(select(DependencyInventory)).all()) == 2
    findings = list(session.scalars(select(SecurityFinding)).all())
    by_id = {finding.advisory_id: finding for finding in findings}
    assert set(by_id) == {"RUSTSEC-2025-0001", "RUSTSEC-2025-0002"}
    assert by_id["RUSTSEC-2025-0001"].severity == "HIGH"
    assert by_id["RUSTSEC-2025-0002"].severity == "UNRATED"
    assert all(finding.status == "ADVISORY" for finding in findings)
    assert all(finding.confidence == "POSSIBLE" for finding in findings)
    assert all("reachability" in finding.explanation for finding in findings)
    assert all(
        reference.startswith("https://")
        for finding in findings
        for reference in finding.evidence_refs
    )


def test_osv_sync_rejects_missing_release_and_unsafe_version(session) -> None:
    with pytest.raises(CrawlerError, match="dotted numeric"):
        asyncio.run(sync_android_cargo_lockfile(session, version="../main"))
    with pytest.raises(CrawlerError, match="not stored"):
        asyncio.run(sync_android_cargo_lockfile(session, version="1.64.0"))


def test_osv_sync_rejects_mismatched_result_count(session) -> None:
    session.add(
        Release(
            platform="android",
            version="1.64.0",
            source_url="https://github.com/nicegram/Nicegram-Android/releases/tag/1.64.0",
            metadata_json={},
        )
    )
    session.flush()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, content=LOCKFILE)
        return httpx.Response(200, json={"results": []})

    async def run_sync() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await sync_android_cargo_lockfile(session, version="1.64.0", client=client)

    with pytest.raises(CrawlerError, match="result count"):
        asyncio.run(run_sync())
