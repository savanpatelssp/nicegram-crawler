"""Bounded, read-only OSV checks for a public Android wallet Cargo.lock."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from nicegram_crawler.core.exceptions import CrawlerError
from nicegram_crawler.database.models import DependencyInventory, Release
from nicegram_crawler.intelligence.history import record_security_finding

RAW_HOST = "raw.githubusercontent.com"
OSV_BATCH_URL = "https://api.osv.dev/v1/querybatch"
LOCKFILE_TEMPLATE = (
    "https://raw.githubusercontent.com/nicegram/Nicegram-Android/{version}/"
    "TMessagesProj/jni/gram-wallet/Cargo.lock"
)
MAX_LOCKFILE_BYTES = 2_000_000
MAX_OSV_RESPONSE_BYTES = 5_000_000
MAX_PACKAGES = 1_000
BATCH_SIZE = 100
CRATES_IO_SOURCES = {
    "registry+https://github.com/rust-lang/crates.io-index",
    "sparse+https://index.crates.io/",
}
VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?\Z")


@dataclass(frozen=True, slots=True)
class LockedPackage:
    name: str
    version: str


@dataclass(frozen=True, slots=True)
class OSVSyncResult:
    version: str
    source_sha256: str
    packages_seen: int
    inventory_created: int
    advisories_matched: int
    findings_created: int


def parse_crates_io_lockfile(content: bytes) -> list[LockedPackage]:
    """Read only canonical crates.io registry packages from a Cargo.lock file."""
    if len(content) > MAX_LOCKFILE_BYTES:
        raise CrawlerError("The official Cargo.lock exceeds the configured size limit.")
    try:
        document = tomllib.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise CrawlerError("The official Cargo.lock is not valid UTF-8 TOML.") from exc

    raw_packages = document.get("package")
    if not isinstance(raw_packages, list):
        raise CrawlerError("The official Cargo.lock has no package inventory.")
    packages: set[tuple[str, str]] = set()
    for item in raw_packages:
        if not isinstance(item, dict) or item.get("source") not in CRATES_IO_SOURCES:
            continue
        name, version = item.get("name"), item.get("version")
        if not isinstance(name, str) or not isinstance(version, str):
            raise CrawlerError("A registry package in Cargo.lock has no name or version.")
        if not name.strip() or not version.strip():
            raise CrawlerError("A registry package in Cargo.lock has an empty name or version.")
        packages.add((name, version))
    if len(packages) > MAX_PACKAGES:
        raise CrawlerError("The official Cargo.lock exceeds the package query limit.")
    return [LockedPackage(name, version) for name, version in sorted(packages)]


async def sync_android_cargo_lockfile(
    session: Session,
    *,
    version: str,
    client: httpx.AsyncClient | None = None,
) -> OSVSyncResult:
    """Persist an official lockfile inventory and query OSV by exact crate versions.

    OSV exact-version results are recorded as possible exposure, not as proof of
    runtime reachability or exploitability.
    """
    normalized_version = version.strip()
    if not VERSION_PATTERN.fullmatch(normalized_version):
        raise CrawlerError("Android release version must be a dotted numeric version.")
    release = session.scalar(
        select(Release).where(Release.platform == "android", Release.version == normalized_version)
    )
    if release is None:
        raise CrawlerError("The requested Android release is not stored in the database.")

    lockfile_url = LOCKFILE_TEMPLATE.format(version=normalized_version)
    if urlparse(lockfile_url).hostname != RAW_HOST:
        raise CrawlerError("The configured lockfile source is not an approved official host.")

    owns_client = client is None
    http = client or httpx.AsyncClient(
        timeout=httpx.Timeout(30.0, connect=10.0), follow_redirects=False
    )
    try:
        content = await _get_bounded(http, lockfile_url, MAX_LOCKFILE_BYTES)
        packages = parse_crates_io_lockfile(content)
        if not packages:
            raise CrawlerError("No crates.io package versions were found in the official lockfile.")
        source_sha256 = hashlib.sha256(content).hexdigest()
        captured = {
            (row.ecosystem, row.package_name, row.package_version, row.source_sha256)
            for row in session.scalars(
                select(DependencyInventory).where(
                    DependencyInventory.release_id == release.id,
                    DependencyInventory.source_sha256 == source_sha256,
                )
            ).all()
        }
        inventory_created = 0
        for package in packages:
            package_key = ("crates.io", package.name, package.version, source_sha256)
            if package_key in captured:
                continue
            session.add(
                DependencyInventory(
                    release_id=release.id,
                    ecosystem="crates.io",
                    package_name=package.name,
                    package_version=package.version,
                    source_url=lockfile_url,
                    source_sha256=source_sha256,
                )
            )
            captured.add(package_key)
            inventory_created += 1
        session.flush()

        results = await _query_osv(http, packages)
        findings_created = 0
        advisory_keys: set[tuple[str, str, str]] = set()
        for package, result in zip(packages, results, strict=True):
            for advisory in _advisories(result):
                advisory_id = advisory["id"]
                advisory_key = (package.name, package.version, advisory_id)
                if advisory_key in advisory_keys:
                    continue
                advisory_keys.add(advisory_key)
                advisory_url = f"https://osv.dev/vulnerability/{advisory_id}"
                severity = _normalize_severity(advisory)
                _, created = record_security_finding(
                    session,
                    platform="android",
                    version=normalized_version,
                    category="DEPENDENCY_ADVISORY",
                    severity=severity,
                    status="ADVISORY",
                    confidence="POSSIBLE",
                    affected_component=f"crates.io:{package.name}@{package.version}",
                    advisory_id=advisory_id,
                    advisory_url=advisory_url,
                    explanation=(
                        f"OSV returned {advisory_id} for the exact locked crates.io version "
                        f"{package.name}@{package.version}. This indicates a possible exposure; "
                        "dependency reachability and runtime impact have not been established."
                    ),
                    recommendation=(
                        "Review the advisory's affected-version details and the dependency's use "
                        "in the application, then plan and verify any update."
                    ),
                    evidence_refs=[lockfile_url, advisory_url],
                )
                findings_created += int(created)

        return OSVSyncResult(
            version=normalized_version,
            source_sha256=source_sha256,
            packages_seen=len(packages),
            inventory_created=inventory_created,
            advisories_matched=len(advisory_keys),
            findings_created=findings_created,
        )
    finally:
        if owns_client:
            await http.aclose()


async def _get_bounded(client: httpx.AsyncClient, url: str, limit: int) -> bytes:
    async with client.stream("GET", url) as response:
        response.raise_for_status()
        if response.url.host != RAW_HOST:
            raise CrawlerError("The lockfile request resolved to an unapproved host.")
        return await _read_bounded(response, limit, "The official Cargo.lock")


async def _query_osv(
    client: httpx.AsyncClient, packages: list[LockedPackage]
) -> list[dict[str, Any]]:
    all_results: list[dict[str, Any]] = []
    for start in range(0, len(packages), BATCH_SIZE):
        batch = packages[start : start + BATCH_SIZE]
        payload = {
            "queries": [
                {
                    "package": {"ecosystem": "crates.io", "name": package.name},
                    "version": package.version,
                }
                for package in batch
            ]
        }
        async with client.stream("POST", OSV_BATCH_URL, json=payload) as response:
            response.raise_for_status()
            if response.url.host != "api.osv.dev":
                raise CrawlerError("The advisory request resolved to an unapproved host.")
            body = await _read_bounded(response, MAX_OSV_RESPONSE_BYTES, "The OSV response")
        try:
            parsed: Any = json.loads(body)
        except json.JSONDecodeError as exc:
            raise CrawlerError("OSV returned invalid JSON.") from exc
        raw_results = parsed.get("results") if isinstance(parsed, dict) else None
        if not isinstance(raw_results, list) or len(raw_results) != len(batch):
            raise CrawlerError("OSV returned a result count that does not match the query batch.")
        for result in raw_results:
            if not isinstance(result, dict):
                raise CrawlerError("OSV returned a malformed query result.")
            all_results.append(result)
    return all_results


async def _read_bounded(response: httpx.Response, limit: int, label: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > limit:
            raise CrawlerError(f"{label} exceeds the configured size limit.")
        chunks.append(chunk)
    return b"".join(chunks)


def _advisories(result: dict[str, Any]) -> list[dict[str, Any]]:
    raw = result.get("vulns", [])
    if not isinstance(raw, list):
        raise CrawlerError("OSV returned a malformed advisory list.")
    advisories: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise CrawlerError("OSV returned an advisory without a valid identifier.")
        advisories.append(item)
    return advisories


def _normalize_severity(advisory: dict[str, Any]) -> str:
    database_specific = advisory.get("database_specific")
    candidate = database_specific.get("severity") if isinstance(database_specific, dict) else None
    if not isinstance(candidate, str):
        return "UNRATED"
    severity = candidate.strip().upper()
    normalized = {"MODERATE": "MEDIUM", "SEVERE": "HIGH"}.get(severity, severity)
    if normalized in {"LOW", "MEDIUM", "HIGH", "CRITICAL"}:
        return normalized
    return "UNRATED"
