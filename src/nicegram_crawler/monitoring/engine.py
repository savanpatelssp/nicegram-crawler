"""Centralized, idempotent orchestration for configured public sources."""

import asyncio
import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from nicegram_crawler.changes.detector import compare_structured
from nicegram_crawler.changes.models import ChangeEvent
from nicegram_crawler.core.config import load_runtime_settings, validate_config
from nicegram_crawler.core.config.settings import SourceConfig
from nicegram_crawler.core.exceptions import CrawlerError
from nicegram_crawler.database.models import (
    ChangeEventRecord,
    Crawl,
    EvidenceRecord,
    Release,
    Snapshot,
    Source,
)
from nicegram_crawler.database.session import create_database_engine, create_session_factory
from nicegram_crawler.intelligence.history import (
    discover_features_from_release,
    generate_release_dna,
)
from nicegram_crawler.monitoring.collectors import CollectorRegistry
from nicegram_crawler.monitoring.collectors.website import normalize_public_url
from nicegram_crawler.snapshots.manager import SnapshotManager


@dataclass(frozen=True, slots=True)
class CrawlRunResult:
    run_id: str
    total_sources: int
    succeeded: int
    failed: int
    skipped: int
    changes: int


class CrawlEngine:
    """Run collectors independently and persist evidence through shared services."""

    def __init__(
        self,
        config_dir: Path = Path("config"),
        *,
        registry: CollectorRegistry | None = None,
        max_concurrency: int | None = None,
    ) -> None:
        if max_concurrency is not None and (max_concurrency < 1 or max_concurrency > 20):
            raise ValueError("max_concurrency must be between 1 and 20.")
        self.config_dir = config_dir
        self.registry = registry
        self.max_concurrency = max_concurrency

    async def run(self, *, force: bool = False, platform: str = "all") -> CrawlRunResult:
        normalized_platform = platform.strip().lower()
        if normalized_platform not in {"android", "ios", "all"}:
            raise ValueError("platform must be android, ios, or all.")
        crawler, configured, _ = validate_config(self.config_dir)
        settings = load_runtime_settings(self.config_dir)
        selected_sources = [
            source
            for source in configured.sources
            if normalized_platform == "all" or source.platform.lower() == normalized_platform
        ]
        if not crawler.monitoring.enabled:
            enabled_count = sum(source.enabled for source in selected_sources)
            run_id = str(uuid4())
            return CrawlRunResult(run_id, enabled_count, 0, 0, enabled_count, 0)
        if self.registry is None:
            self.registry = CollectorRegistry(
                request_timeout_seconds=crawler.monitoring.request_timeout_seconds,
                max_github_pages=crawler.monitoring.max_github_pages,
            )
        registry = self.registry
        assert registry is not None
        sources = [source for source in selected_sources if source.enabled]
        run_id = str(uuid4())
        engine = create_database_engine(settings.database_url)
        factory = create_session_factory(engine)
        manager = SnapshotManager(crawler.storage.snapshot_dir)
        try:
            self._sync_sources(factory, configured.sources)
            semaphore = asyncio.Semaphore(
                self.max_concurrency or crawler.monitoring.max_concurrency
            )

            async def one(source: SourceConfig) -> tuple[str, str]:
                async with semaphore:
                    try:
                        status = await self._run_source(
                            factory, manager, registry, source, run_id, force=force
                        )
                        return status, source.id
                    except Exception as exc:
                        # Defensive boundary: one invalid source must never cancel other collectors.
                        return f"FAILED:{type(exc).__name__}", source.id

            outcomes = await asyncio.gather(*(one(source) for source in sources))
            succeeded = sum(status == "SUCCEEDED" for status, _ in outcomes)
            failed = sum(status.startswith("FAILED") for status, _ in outcomes)
            skipped = sum(status == "SKIPPED" for status, _ in outcomes)
            changes = sum(status == "CHANGED" for status, _ in outcomes)
            succeeded += changes
            return CrawlRunResult(run_id, len(sources), succeeded, failed, skipped, changes)
        finally:
            engine.dispose()

    def _sync_sources(self, factory: Any, sources: list[SourceConfig]) -> None:
        with factory() as session:
            for item in sources:
                row = session.get(Source, item.id)
                values = {
                    "name": item.name,
                    "platform": item.platform,
                    "collector_type": item.collector_type,
                    "url": str(item.url),
                    "enabled": item.enabled,
                    "poll_interval_seconds": item.poll_interval_seconds,
                    "config_json": {
                        **item.options,
                        "max_download_bytes": item.max_download_bytes,
                        "max_response_bytes": item.max_response_bytes,
                    },
                }
                if row is None:
                    session.add(Source(id=item.id, **values))
                else:
                    for key, value in values.items():
                        setattr(row, key, value)
            session.commit()

    async def _run_source(
        self,
        factory: Any,
        manager: SnapshotManager,
        registry: CollectorRegistry,
        source: SourceConfig,
        run_id: str,
        *,
        force: bool,
    ) -> str:
        crawl = Crawl(source_id=source.id, run_id=run_id, status="RUNNING")
        with factory() as session:
            if not force:
                latest_crawl = session.scalar(
                    select(Crawl)
                    .where(Crawl.source_id == source.id, Crawl.status.in_(("SUCCEEDED", "CHANGED")))
                    .order_by(Crawl.completed_at.desc())
                    .limit(1)
                )
                if latest_crawl and latest_crawl.completed_at:
                    completed_at = latest_crawl.completed_at
                    if completed_at.tzinfo is None:
                        completed_at = completed_at.replace(tzinfo=UTC)
                    due_at = completed_at + timedelta(seconds=source.poll_interval_seconds)
                    if due_at > datetime.now(UTC):
                        return "SKIPPED"
            session.add(crawl)
            session.commit()
            previous = session.scalar(
                select(Snapshot)
                .where(Snapshot.source_id == source.id)
                .order_by(Snapshot.captured_at.desc())
                .limit(1)
            )
            try:
                previous_document = manager.load_json(previous) if previous else None
                collector = registry.for_source(source)
                observation = await collector.collect(source, previous_document)
                previous_data = (previous_document or {}).get("data")
                if source.collector_type == "website" and isinstance(previous_data, dict):
                    previous_data = _normalize_website_snapshot(previous_data)
                current_data = observation.data
                if source.collector_type == "website":
                    current_data = _normalize_website_snapshot(current_data)
                if source.collector_type == "github_repository" and isinstance(previous_data, dict):
                    previous_data = _normalize_github_snapshot(previous_data)
                current_payload = {"data": current_data, "_cache": observation.cache}
                current_hash = _canonical_hash(current_data)
                previous_hash = (
                    _canonical_hash(previous_data) if isinstance(previous_data, dict) else None
                )
                if previous is not None and previous_hash == current_hash:
                    crawl.status = "SUCCEEDED"
                    crawl.completed_at = datetime.now(UTC)
                    session.commit()
                    return "SUCCEEDED"
                payload_bytes = json.dumps(
                    current_payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
                snapshot = manager.create(
                    session,
                    source_id=source.id,
                    crawl_id=crawl.id,
                    content=io.BytesIO(payload_bytes),
                    previous_snapshot_id=previous.id if previous else None,
                    version=observation.version,
                    mime_type=observation.mime_type,
                    metadata={
                        **observation.metadata,
                        "normalized_hash": current_hash,
                        "collector_type": source.collector_type,
                    },
                    commit=False,
                )
                self._record_releases(session, source, current_data)
                if previous_data is None:
                    crawl.status = "SUCCEEDED"
                    crawl.completed_at = datetime.now(UTC)
                    session.commit()
                    return "SUCCEEDED"
                comparison = compare_structured(previous_data, current_data)
                if not (comparison.added or comparison.modified or comparison.removed):
                    crawl.status = "SUCCEEDED"
                    crawl.completed_at = datetime.now(UTC)
                    session.commit()
                    return "SUCCEEDED"
                event_id = str(uuid4())
                evidence_rows = [
                    EvidenceRecord(
                        id=str(uuid4()),
                        event_id=event_id,
                        evidence_type="source_snapshot",
                        uri=str(source.url),
                        description=description,
                        sha256=digest,
                        metadata_json={"snapshot_id": snapshot_id, "source_id": source.id},
                    )
                    for snapshot_id, digest, description in (
                        (previous.id, previous.sha256, "Previous normalized source snapshot."),
                        (snapshot.id, snapshot.sha256, "Current normalized source snapshot."),
                    )
                ]
                if source.collector_type == "github_repository":
                    evidence_rows.extend(
                        _github_evidence_records(event_id, str(source.url), observation.data)
                    )
                event = ChangeEvent(
                    id=event_id,
                    source_id=source.id,
                    platform=source.platform,
                    category=_event_category(source, comparison),
                    previous_artifact_ref=previous.content_path,
                    current_artifact_ref=snapshot.content_path,
                    previous_sha256=previous.sha256,
                    current_sha256=snapshot.sha256,
                    added_items=tuple(comparison.added),
                    modified_items=tuple(comparison.modified),
                    removed_items=tuple(comparison.removed),
                    evidence_refs=tuple(f"evidence:{item.id}" for item in evidence_rows),
                )
                record = ChangeEventRecord(
                    id=event.id,
                    dedupe_key=event.dedupe_key,
                    source_id=event.source_id,
                    platform=event.platform,
                    category=event.category,
                    detected_at=event.detected_at,
                    previous_artifact_ref=event.previous_artifact_ref,
                    current_artifact_ref=event.current_artifact_ref,
                    previous_sha256=event.previous_sha256,
                    current_sha256=event.current_sha256,
                    added_items=[item.model_dump(mode="json") for item in event.added_items],
                    modified_items=[item.model_dump(mode="json") for item in event.modified_items],
                    removed_items=[item.model_dump(mode="json") for item in event.removed_items],
                    evidence_refs=list(event.evidence_refs),
                    status=event.status.value,
                )
                session.add(record)
                session.add_all(evidence_rows)
                crawl.status = "CHANGED"
                crawl.completed_at = datetime.now(UTC)
                session.commit()
                return "CHANGED"
            except Exception as exc:
                session.rollback()
                crawl.status = "FAILED"
                crawl.error_summary = _safe_error_summary(exc)
                crawl.completed_at = datetime.now(UTC)
                session.add(crawl)
                session.commit()
                return f"FAILED:{type(exc).__name__}"

    def _record_releases(
        self, session: Session, source: SourceConfig, data: dict[str, Any]
    ) -> None:
        releases = data.get("releases")
        if not isinstance(releases, list):
            return
        tags = data.get("tags", [])
        tag_shas = (
            {
                tag.get("name"): tag.get("sha")
                for tag in tags
                if isinstance(tag, dict) and isinstance(tag.get("name"), str)
            }
            if isinstance(tags, list)
            else {}
        )
        for item in releases:
            if not isinstance(item, dict) or not isinstance(item.get("tag_name"), str):
                continue
            tag_name = item["tag_name"]
            version, build_number = _release_identity(source.platform, item)
            release_date = item.get("published_at")
            try:
                released_at = (
                    datetime.fromisoformat(release_date.replace("Z", "+00:00"))
                    if isinstance(release_date, str)
                    else None
                )
            except ValueError:
                released_at = None
            assets = item.get("assets", [])
            apk = (
                next(
                    (
                        asset
                        for asset in assets
                        if isinstance(asset, dict)
                        and str(asset.get("name", "")).lower().endswith(".apk")
                    ),
                    None,
                )
                if isinstance(assets, list)
                else None
            )
            digest = None
            if isinstance(apk, dict) and isinstance(apk.get("digest"), str):
                digest = apk["digest"].removeprefix("sha256:")
                if len(digest) != 64:
                    digest = None
            source_entry: dict[str, Any] = {
                "collector_type": source.collector_type,
                "tag_name": tag_name,
                "name": item.get("name"),
                "source_url": item.get("html_url"),
                "published_at": release_date,
                "release_notes": item.get("release_notes"),
                "assets": [
                    {
                        key: asset.get(key)
                        for key in ("name", "size", "browser_download_url", "digest")
                    }
                    for asset in assets
                    if isinstance(asset, dict)
                ],
            }
            comparison = data.get("release_comparison")
            if (
                isinstance(comparison, dict)
                and comparison.get("available") is True
                and comparison.get("head_tag") == tag_name
            ):
                source_entry["comparison"] = comparison
            metadata: dict[str, Any] = {
                "name": item.get("name"),
                "prerelease": item.get("prerelease"),
                "source_releases": {source.id: source_entry},
            }
            if item.get("release_notes"):
                metadata["release_notes"] = item["release_notes"]
            if build_number is not None:
                metadata["build_number"] = build_number
            for key in ("bundle_id", "minimum_os_version"):
                if item.get(key) is not None:
                    metadata[key] = item[key]

            release = session.scalar(
                select(Release).where(
                    Release.platform == source.platform,
                    Release.version == version,
                )
            )
            if release is None:
                release = Release(
                    platform=source.platform,
                    version=version,
                    source_id=source.id,
                    commit_sha=tag_shas.get(tag_name),
                    released_at=released_at,
                    source_url=item.get("html_url"),
                    artifact_url=apk.get("browser_download_url") if apk else None,
                    artifact_sha256=digest,
                    artifact_size=apk.get("size") if apk else None,
                    version_code=build_number,
                    metadata_json=metadata,
                )
                session.add(release)
                session.flush()
            else:
                existing_metadata = (
                    dict(release.metadata_json)
                    if isinstance(release.metadata_json, dict)
                    else {}
                )
                existing_sources = existing_metadata.get("source_releases", {})
                source_releases = (
                    dict(existing_sources) if isinstance(existing_sources, dict) else {}
                )
                source_releases[source.id] = source_entry
                existing_metadata["source_releases"] = source_releases
                if build_number is not None:
                    existing_metadata["build_number"] = build_number
                    release.version_code = build_number
                if item.get("release_notes") and (
                    source.collector_type == "app_store"
                    or not existing_metadata.get("release_notes")
                ):
                    existing_metadata["release_notes"] = item["release_notes"]
                for key in ("bundle_id", "minimum_os_version"):
                    if item.get(key) is not None:
                        existing_metadata[key] = item[key]
                if not release.source_url and isinstance(item.get("html_url"), str):
                    release.source_url = item["html_url"]
                if not release.commit_sha:
                    release.commit_sha = tag_shas.get(tag_name)
                if not release.artifact_url and apk:
                    release.artifact_url = apk.get("browser_download_url")
                    release.artifact_sha256 = digest
                    release.artifact_size = apk.get("size")
                release.metadata_json = existing_metadata
                session.flush()

            # Every observed release gets a deterministic metadata profile. Explicit
            # notes may produce only POSSIBLE discoveries; absent details stay unknown.
            generate_release_dna(session, platform=release.platform, version=release.version)
            discover_features_from_release(session, release)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            raise


def _release_identity(platform: str, item: dict[str, Any]) -> tuple[str, int | None]:
    """Normalize official iOS build tags when the release title supplies the version."""
    tag_name = str(item["tag_name"])
    if platform.strip().lower() != "ios":
        return tag_name, None
    candidates = (item.get("name"), item.get("release_notes"))
    pattern = re.compile(r"(?i)nicegram(?:\s+for\s+ios)?\s+(\d+(?:\.\d+){1,3})\s*\((\d+)\)")
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        match = pattern.search(candidate)
        if match:
            return match.group(1), int(match.group(2))
    return tag_name, None


def _canonical_hash(value: dict[str, Any]) -> str:
    serialized = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _normalize_website_snapshot(data: dict[str, Any]) -> dict[str, Any]:
    """Apply current URL normalization to old snapshots before comparison."""
    normalized = dict(data)
    for key in ("links", "resources"):
        values = normalized.get(key)
        if isinstance(values, list):
            normalized[key] = sorted(
                {normalize_public_url(value) for value in values if isinstance(value, str)}
            )
    if isinstance(normalized.get("url"), str):
        normalized["url"] = normalize_public_url(normalized["url"])
        host = (urlparse(normalized["url"]).hostname or "").lower()
        if host in {"t.me", "telegram.me", "www.telegram.me"}:
            page_text = normalized.get("text")
            if isinstance(page_text, str):
                normalized["text"] = _normalize_telegram_preview_text(page_text)
    return normalized


def _normalize_telegram_preview_text(value: str) -> str:
    """Drop audience/reaction counters that change independently of announcements."""
    text = re.sub(
        r"\b\d+(?:[.,]\d+)?\s*[KMB]?\s+(?:views?|subscribers?)\b",
        " ",
        value,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\b\d+\s+(?:files?|links?)\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(
        r"(?:❤|❤️|👍|🔥|🤩|🥰|🎉|✅|💯|👏|😍|🙌|⚡|😎|🫡)\s*\d+(?:[.,]\d+)?[KMB]?",
        " ",
        text,
    )
    return re.sub(r"\s+", " ", text).strip()


def _normalize_github_snapshot(data: dict[str, Any]) -> dict[str, Any]:
    """Ignore collector diagnostics introduced after older snapshots were captured."""
    normalized = dict(data)
    normalized.pop("collection_limits", None)
    return normalized


def _event_category(source: SourceConfig, comparison: Any) -> str:
    if source.collector_type == "github_repository":
        return "GITHUB_REPOSITORY_CHANGED"
    return "PUBLIC_PAGE_CHANGED"


def _safe_error_summary(exc: Exception) -> str:
    if isinstance(exc, CrawlerError):
        message = str(exc)
    elif isinstance(exc, SQLAlchemyError):
        message = "Database operation failed."
    else:
        message = f"Collector failed ({type(exc).__name__})."
    return message[:1000]


def _github_evidence_records(
    event_id: str, source_url: str, data: dict[str, Any]
) -> list[EvidenceRecord]:
    """Persist per-file patches and commit metadata as separately citable evidence."""
    records: list[EvidenceRecord] = []
    files: dict[str, dict[str, Any]] = {}
    for collection in (data.get("head_changes"),):
        if isinstance(collection, list):
            for item in collection:
                if isinstance(item, dict) and isinstance(item.get("filename"), str):
                    files[item["filename"]] = item
    for filename, item in sorted(files.items()):
        lowered = filename.lower()
        if "strings.xml" in lowered or "/values-" in lowered:
            kind = "translation_update"
        elif "libs.versions" in lowered or "version_catalog" in lowered:
            kind = "dependency_update"
        elif lowered.endswith((".gradle", ".gradle.kts")):
            kind = "build_configuration"
        else:
            kind = "github_diff"
        status = item.get("status", "modified")
        records.append(
            EvidenceRecord(
                id=str(uuid4()),
                event_id=event_id,
                evidence_type=kind,
                uri=item.get("blob_url") or source_url,
                description=f"GitHub file diff: {filename} ({status}).",
                metadata_json={
                    "filename": filename,
                    "status": status,
                    "additions": item.get("additions"),
                    "deletions": item.get("deletions"),
                    "patch": item.get("patch", ""),
                },
            )
        )
    commits = data.get("compared_commits", [])
    if isinstance(commits, list):
        for commit in commits:
            if not isinstance(commit, dict):
                continue
            sha = commit.get("sha")
            records.append(
                EvidenceRecord(
                    id=str(uuid4()),
                    event_id=event_id,
                    evidence_type="commit_metadata",
                    uri=commit.get("url") or source_url,
                    description=(
                        f"Commit message (unverified author intent): {commit.get('message', '')}"
                    ),
                    metadata_json={
                        "sha": sha,
                        "author": commit.get("author"),
                        "date": commit.get("date"),
                    },
                )
            )
    return records
