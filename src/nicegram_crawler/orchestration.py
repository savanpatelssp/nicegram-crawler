"""Restart-safe source monitoring, release analysis, and Review Desk orchestration."""

import asyncio
import hashlib
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from nicegram_crawler.core.config import (
    load_runtime_settings,
    load_telegram_config,
    validate_config,
)
from nicegram_crawler.core.exceptions import AIProviderError, CrawlerError, PipelineBusyError
from nicegram_crawler.database.models import (
    AIAnalysis,
    ChangeEventRecord,
    ChangelogReport,
    EvidenceRecord,
    PipelineJob,
    PipelineLease,
    PipelineRun,
    Release,
    Source,
)
from nicegram_crawler.database.models.entities import utc_now
from nicegram_crawler.database.session import create_database_engine, create_session_factory
from nicegram_crawler.intelligence.changelog import generate_changelog, persist_changelog
from nicegram_crawler.intelligence.evidence import AnalysisResponse, EvidenceItem
from nicegram_crawler.intelligence.history import generate_release_dna
from nicegram_crawler.intelligence.investigation import analyze_and_store
from nicegram_crawler.intelligence.providers import create_provider
from nicegram_crawler.intelligence.providers.base import AIProvider, RequestOptions
from nicegram_crawler.intelligence.review import ReportWorkflowService
from nicegram_crawler.monitoring import CrawlEngine, CrawlRunResult
from nicegram_crawler.monitoring.apk import APKInspection, get_cached_official_apk, inspect_apk
from nicegram_crawler.notifications.dispatch import NotificationDispatcher
from nicegram_crawler.notifications.routing import Channel
from nicegram_crawler.snapshots.storage import sha256_file

LOGGER = logging.getLogger(__name__)
LEASE_ID = "automatic-release-intelligence"
EVENT_ANALYSIS = "EVENT_ANALYSIS"
RELEASE_REPORT = "RELEASE_REPORT"
MAX_JOB_ATTEMPTS = 5
JOB_LEASE_SECONDS = 1_800
MAX_APK_DOWNLOAD_BYTES = 1_073_741_824


class Crawler(Protocol):
    async def run(self, *, force: bool = False) -> CrawlRunResult: ...


@dataclass(frozen=True, slots=True)
class PipelineRunResult:
    run_id: str
    status: str
    crawl: CrawlRunResult | None
    queued_jobs: int
    processed_jobs: int
    reports_created: int
    error: str | None = None


class AutomaticReleasePipeline:
    """Run a crawl, persist eligible work, and process it with bounded retries."""

    def __init__(
        self,
        config_dir: Path = Path("config"),
        *,
        registry: Any | None = None,
        crawler: Crawler | None = None,
        provider: AIProvider | None = None,
        apk_client: httpx.AsyncClient | None = None,
        run_apk_tools: bool = True,
    ) -> None:
        self.config_dir = config_dir
        self.crawler = crawler or CrawlEngine(config_dir, registry=registry)
        self.provider = provider
        self.apk_client = apk_client
        self.run_apk_tools = run_apk_tools

    async def run_once(self, *, force: bool = False, max_jobs: int = 10) -> PipelineRunResult:
        if not 1 <= max_jobs <= 100:
            raise ValueError("max_jobs must be between 1 and 100.")
        settings = load_runtime_settings(self.config_dir)
        engine = create_database_engine(settings.database_url)
        factory = create_session_factory(engine)
        owner_id = str(uuid4())
        crawl_result: CrawlRunResult | None = None
        run_id = str(uuid4())
        cutoff = utc_now()
        queued_jobs = processed_jobs = reports_created = 0
        run_error: str | None = None
        partial = False
        heartbeat_task: asyncio.Task[None] | None = None
        pipeline_started = False
        summary: dict[str, Any] = {}
        dispatcher = _build_notification_dispatcher(settings, self.config_dir)
        try:
            with factory() as session:
                if not _acquire_lease(session, owner_id):
                    raise PipelineBusyError(
                        "Another release-intelligence worker is already active."
                    )
                cutoff = _start_pipeline_run(session, run_id)
                pipeline_started = True
                _notify_pipeline(
                    factory,
                    dispatcher,
                    run_id=run_id,
                    notification_key="pipeline_started",
                    title="Pipeline started",
                    body=f"Pipeline run: {run_id}",
                    status="PENDING",
                )
            heartbeat_task = asyncio.create_task(_lease_heartbeat(factory, owner_id))
            LOGGER.info("pipeline cycle started", extra={"crawl_id": run_id})

            try:
                crawl_result = await self.crawler.run(force=force)
                crawl_status = (
                    "WARNING" if crawl_result.failed or crawl_result.skipped else "SUCCEEDED"
                )
                _notify_pipeline(
                    factory,
                    dispatcher,
                    run_id=run_id,
                    notification_key="crawl_completed",
                    title="Crawl completed",
                    body=(
                        f"Crawl run: {crawl_result.run_id}\n"
                        f"Sources: {crawl_result.total_sources}\n"
                        f"Succeeded: {crawl_result.succeeded}\n"
                        f"Failed: {crawl_result.failed}\n"
                        f"Skipped: {crawl_result.skipped}\n"
                        f"Changes: {crawl_result.changes}"
                    ),
                    status=crawl_status,
                    warnings=(
                        (f"{crawl_result.failed} source(s) failed.",) if crawl_result.failed else ()
                    )
                    + (
                        (f"{crawl_result.skipped} source(s) were skipped.",)
                        if crawl_result.skipped
                        else ()
                    ),
                )
            except Exception as exc:
                run_error = f"Source monitoring failed ({type(exc).__name__})."
                partial = True
                LOGGER.error(run_error, extra={"crawl_id": run_id})
                _notify_pipeline(
                    factory,
                    dispatcher,
                    run_id=run_id,
                    notification_key="crawl_failed",
                    title="Crawl failed",
                    body=f"Source collection stopped with {type(exc).__name__}.",
                    status="FAILED",
                )

            _renew_lease(factory, owner_id)
            with factory() as session:
                new_releases = _new_releases(session, cutoff)
                release_ids: list[str] = []
                for new_release in new_releases:
                    previous = _previous_release(session, new_release)
                    _ensure_release_event(session, new_release, previous, ())
                    release_ids.append(new_release.id)
                session.commit()
            for release_id in release_ids:
                with factory() as session:
                    release_row = session.get(Release, release_id)
                    if release_row is None:
                        raise CrawlerError("New release disappeared during processing.")
                    previous = _previous_release(session, release_row)
                    limitations = await self._prepare_release_evidence(
                        session, release_row, previous
                    )
                    _add_release_limitations(session, release_row, limitations)
                    if _enqueue_job(
                        session,
                        job_key=f"release-report:{release_row.id}",
                        kind=RELEASE_REPORT,
                        release_id=release_row.id,
                    ):
                        queued_jobs += 1
                    queued_jobs += _enqueue_release_event_jobs(session, release_row)
                    session.commit()
            try:
                _notify_collected_events(factory, dispatcher, cutoff)
            except Exception as exc:
                LOGGER.warning(
                    "Collected-event notifications were skipped (%s).", type(exc).__name__
                )
            with factory() as session:
                queued_jobs += _enqueue_recent_event_jobs(session, cutoff)
                session.commit()
            _notify_pipeline(
                factory,
                dispatcher,
                run_id=run_id,
                notification_key="jobs_queued",
                title="Pipeline jobs queued",
                body=f"New durable jobs queued: {queued_jobs}",
                status="INFO",
            )

            provider, options, provider_error = self._configured_provider()
            if provider_error:
                partial = True
                run_error = run_error or provider_error
                LOGGER.warning(provider_error, extra={"crawl_id": run_id})

            for _ in range(max_jobs):
                _renew_lease(factory, owner_id)
                with factory() as session:
                    job = _claim_next_job(session, provider_available=provider is not None)
                    if job is None:
                        break
                    job_id = job.id
                    job_kind = job.kind
                    job_attempt = job.attempt_count
                    session.commit()
                if job_attempt > 1:
                    _notify_pipeline(
                        factory,
                        dispatcher,
                        run_id=run_id,
                        notification_key=f"job_retry:{job_id}:{job_attempt}",
                        title="Pipeline job retried",
                        body=(
                            f"Job type: {job_kind}\n"
                            f"Job: {job_id}\n"
                            f"Attempt: {job_attempt} of {MAX_JOB_ATTEMPTS}"
                        ),
                        status="WARNING",
                    )
                try:
                    if job_kind == EVENT_ANALYSIS:
                        assert provider is not None
                        await self._process_event_job(
                            factory, job_id, provider, options, dispatcher
                        )
                    elif job_kind == RELEASE_REPORT:
                        created = self._process_release_job(factory, job_id, dispatcher)
                        reports_created += int(created)
                    else:
                        raise CrawlerError("Unknown automatic pipeline job type.")
                    _finish_job(factory, job_id, status="SUCCEEDED")
                    _notify_pipeline(
                        factory,
                        dispatcher,
                        run_id=run_id,
                        notification_key=f"job_completed:{job_id}",
                        title="Pipeline job completed",
                        body=f"Job type: {job_kind}\nJob: {job_id}\nStatus: completed",
                        status="SUCCEEDED",
                    )
                    processed_jobs += 1
                    LOGGER.info(
                        "pipeline job completed",
                        extra={"crawl_id": run_id, "job_id": job_id},
                    )
                except Exception as exc:
                    partial = True
                    detail = (
                        str(exc)
                        if isinstance(exc, AIProviderError)
                        else type(exc).__name__
                    )
                    safe_error = (
                        f"Pipeline job failed ({type(exc).__name__}): {detail}"
                    )
                    _fail_job(factory, job_id, safe_error)
                    run_error = run_error or safe_error
                    processed_jobs += 1
                    retry_scheduled = job_attempt < MAX_JOB_ATTEMPTS
                    _notify_pipeline(
                        factory,
                        dispatcher,
                        run_id=run_id,
                        notification_key=(
                            f"job_retry_scheduled:{job_id}:{job_attempt}"
                            if retry_scheduled
                            else f"job_failed:{job_id}:{job_attempt}"
                        ),
                        title=(
                            "Pipeline job retry scheduled"
                            if retry_scheduled
                            else "Pipeline job failed"
                        ),
                        body=(
                            f"Job type: {job_kind}\n"
                            f"Job: {job_id}\n"
                            f"Attempt: {job_attempt} of {MAX_JOB_ATTEMPTS}\n"
                            f"Failure type: {type(exc).__name__}"
                        ),
                        status="WARNING" if retry_scheduled else "FAILED",
                    )
                    LOGGER.warning(
                        safe_error,
                        extra={"crawl_id": run_id, "job_id": job_id},
                    )

            pending_jobs, failed_jobs = _job_counts(factory)
            if pending_jobs or failed_jobs or (crawl_result and crawl_result.failed):
                partial = True
            status = "PARTIAL" if partial else "SUCCEEDED"
            summary = {
                "sources": crawl_result.total_sources if crawl_result else 0,
                "crawl_succeeded": crawl_result.succeeded if crawl_result else 0,
                "crawl_failed": crawl_result.failed if crawl_result else 0,
                "crawl_skipped": crawl_result.skipped if crawl_result else 0,
                "source_changes": crawl_result.changes if crawl_result else 0,
                "queued_jobs": queued_jobs,
                "processed_jobs": processed_jobs,
                "pending_jobs": pending_jobs,
                "failed_jobs": failed_jobs,
                "reports_created": reports_created,
            }
            _finish_pipeline_run(factory, run_id, status, summary, run_error)
            _notify_pipeline(
                factory,
                dispatcher,
                run_id=run_id,
                notification_key=f"pipeline_{status.lower()}",
                title=f"Pipeline {status.lower()}",
                body=(
                    f"Sources: {summary['sources']} · failed: {summary['crawl_failed']} · "
                    f"skipped: {summary['crawl_skipped']}\n"
                    f"Jobs queued: {queued_jobs} · processed: {processed_jobs} · "
                    f"pending: {pending_jobs} · failed: {failed_jobs}\n"
                    f"Reports generated: {reports_created}"
                ),
                status=status,
                warnings=(run_error,) if run_error else (),
            )
            return PipelineRunResult(
                run_id,
                status,
                crawl_result,
                queued_jobs,
                processed_jobs,
                reports_created,
                run_error,
            )
        except Exception as exc:
            if pipeline_started:
                safe_error = f"Pipeline cycle failed ({type(exc).__name__})."
                _finish_pipeline_run(
                    factory,
                    run_id,
                    "FAILED",
                    {"error_type": type(exc).__name__},
                    safe_error,
                )
                _notify_pipeline(
                    factory,
                    dispatcher,
                    run_id=run_id,
                    notification_key="pipeline_failed",
                    title="Pipeline failed",
                    body=safe_error,
                    status="FAILED",
                )
            raise
        finally:
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                await asyncio.gather(heartbeat_task, return_exceptions=True)
            _release_lease(factory, owner_id)
            engine.dispose()

    async def run_forever(
        self,
        *,
        interval_seconds: int = 3_600,
        max_jobs: int = 10,
        force: bool = False,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        if not 60 <= interval_seconds <= 604_800:
            raise ValueError("interval_seconds must be between 60 and 604800.")
        stop = stop_event or asyncio.Event()
        LOGGER.info("automatic scheduler started")
        try:
            while not stop.is_set():
                try:
                    await self.run_once(force=force, max_jobs=max_jobs)
                except PipelineBusyError as exc:
                    LOGGER.warning(str(exc))
                except Exception as exc:
                    LOGGER.error("Scheduler cycle failed (%s).", type(exc).__name__)
                if stop.is_set():
                    break
                try:
                    await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
                except TimeoutError:
                    pass
        except asyncio.CancelledError:
            LOGGER.info("automatic scheduler received a shutdown request")
            raise
        finally:
            LOGGER.info("automatic scheduler stopped")

    def _configured_provider(
        self,
    ) -> tuple[AIProvider | None, RequestOptions, str | None]:
        if self.provider is not None:
            try:
                _, _, config = validate_config(self.config_dir)
                return (
                    self.provider,
                    RequestOptions(
                        timeout_seconds=config.request_timeout_seconds,
                        max_retries=config.max_retries,
                    ),
                    None,
                )
            except Exception:
                return self.provider, RequestOptions(), None
        try:
            _, _, config = validate_config(self.config_dir)
            settings = load_runtime_settings(self.config_dir)
            if not config.provider or not config.model:
                raise AIProviderError("AI provider and model are not configured.")
            if config.provider.lower().replace("-", "_") != "openai_compatible":
                raise AIProviderError(
                    "Automatic release intelligence requires the configured "
                    "OpenRouter-compatible provider."
                )
            if str(config.base_url) != "https://openrouter.ai/api/v1":
                raise AIProviderError(
                    "Automatic release intelligence requires the OpenRouter API URL."
                )
            if config.model != "deepseek/deepseek-v4-flash-0731":
                raise AIProviderError(
                    "Automatic release intelligence requires deepseek/deepseek-v4-flash-0731; "
                    "no model fallback is configured."
                )
            if not settings.ai_provider_api_key:
                raise AIProviderError("Set AI_PROVIDER_API_KEY to process queued AI jobs.")
            provider = create_provider(
                config.provider,
                config.model,
                api_key=settings.ai_provider_api_key,
                base_url=str(config.base_url),
            )
            return (
                provider,
                RequestOptions(
                    timeout_seconds=config.request_timeout_seconds,
                    max_retries=config.max_retries,
                ),
                None,
            )
        except Exception as exc:
            if isinstance(exc, CrawlerError):
                return None, RequestOptions(), str(exc)
            return (
                None,
                RequestOptions(),
                f"AI provider configuration failed ({type(exc).__name__}).",
            )

    async def _prepare_release_evidence(
        self, session: Session, release: Release, previous: Release | None
    ) -> list[str]:
        if release.platform != "android":
            return [
                "iOS artifact inspection is unavailable; no IPA was downloaded or analyzed."
            ]
        limitations = [
            "GitHub release and APK metadata do not prove user-visible functionality.",
            "APK inspection inventories the manifest and files; it does not decompile DEX code.",
            "AI conclusions are evidence-linked interpretations, not independent verification.",
        ]
        if not release.source_id:
            limitations.append(
                "The release has no stored source association; comparison was skipped."
            )
            return limitations
        source = session.get(Source, release.source_id)
        if source is None:
            limitations.append(
                "The configured source record is unavailable; APK size policy could not be read."
            )
            return limitations
        try:
            crawler_config, _, _ = validate_config(self.config_dir)
        except CrawlerError:
            limitations.append("Crawler configuration was unavailable; APK analysis was skipped.")
            return limitations
        asset_url = release.artifact_url
        expected_digest = release.artifact_sha256
        if not asset_url:
            limitations.append(
                "No official APK asset URL was recorded; the APK was not downloaded."
            )
            return limitations
        if not expected_digest:
            limitations.append("No official APK SHA-256 was recorded; the APK was not downloaded.")
            return limitations
        current_digest = _normalize_sha256(expected_digest)
        if current_digest is None:
            limitations.append("The stored APK SHA-256 is invalid; the APK was not downloaded.")
            return limitations
        source_limit = source.config_json.get("max_download_bytes", 268_435_456)
        max_bytes = (
            source_limit
            if isinstance(source_limit, int) and 1_024 <= source_limit <= MAX_APK_DOWNLOAD_BYTES
            else 268_435_456
        )
        if release.artifact_size is not None and release.artifact_size > max_bytes:
            limitations.append(
                f"Official APK size {release.artifact_size} bytes exceeds the "
                f"{max_bytes}-byte limit; it was not downloaded."
            )
            return limitations
        cache_dir = crawler_config.storage.snapshot_dir.parent / "apk-cache"
        event_id = _release_event_id(release.id)
        existing_records = list(
            session.scalars(select(EvidenceRecord).where(EvidenceRecord.event_id == event_id)).all()
        )
        existing_inspection = next(
            (record for record in existing_records if record.evidence_type == "apk_inspection"),
            None,
        )
        existing_comparison = any(
            record.evidence_type == "apk_comparison" for record in existing_records
        )
        limitations.extend(
            record.description
            for record in existing_records
            if record.evidence_type == "analysis_limitation"
        )
        current_path: Path | None = None
        try:
            if existing_inspection is not None:
                current_path = cache_dir / f"{current_digest}.apk"
                if current_path.is_symlink() or not current_path.is_file():
                    limitations.append(
                        "APK inspection is recorded; the cached APK is unavailable for comparison."
                    )
                    return list(dict.fromkeys(limitations))
            else:
                current_path = await get_cached_official_apk(
                    asset_url,
                    cache_dir,
                    expected_sha256=current_digest,
                    max_bytes=max_bytes,
                    client=self.apk_client,
                )
            current_inspection = inspect_apk(current_path, run_optional_tools=self.run_apk_tools)
            if current_inspection.sha256 != current_digest:
                raise CrawlerError("Cached official APK failed SHA-256 verification.")
            current_summary = _inspection_summary(current_inspection)
            if existing_inspection is None:
                session.add(
                    EvidenceRecord(
                        event_id=event_id,
                        evidence_type="apk_inspection",
                        uri=asset_url,
                        description=(
                            f"SHA-256-verified APK inventory for {release.version}: "
                            f"package={current_inspection.package_name or 'unknown'}, "
                            f"version_code={current_inspection.version_code or 'unknown'}, "
                            f"permissions={len(current_inspection.manifest_permissions)}."
                        ),
                        sha256=current_inspection.sha256,
                        metadata_json={"apk_inspection": current_summary},
                    )
                )
        except Exception as exc:
            limitations.append(f"The official APK could not be inspected ({type(exc).__name__}).")
            LOGGER.warning(
                "official APK inspection skipped (%s)",
                type(exc).__name__,
                extra={"event_id": _release_event_id(release.id)},
            )
            return limitations

        if previous is None or not previous.artifact_sha256:
            limitations.append(
                "No previous verified Android APK digest is available for comparison."
            )
            return limitations
        if existing_comparison:
            return list(dict.fromkeys(limitations))
        previous_digest = _normalize_sha256(previous.artifact_sha256)
        if previous_digest is None:
            limitations.append("Previous release SHA-256 is invalid; comparison was skipped.")
            return limitations
        previous_path = cache_dir / f"{previous_digest}.apk"
        if previous_path.is_symlink() or not previous_path.is_file():
            limitations.append(
                "Previous APK is not in the verified local cache; it was not downloaded."
            )
            return limitations
        try:
            old_digest, old_size = sha256_file(previous_path)
            if old_digest != previous_digest or old_size > MAX_APK_DOWNLOAD_BYTES:
                limitations.append(
                    "Cached previous APK failed integrity or size checks; comparison was skipped."
                )
                return limitations
            old_inspection = inspect_apk(previous_path, run_optional_tools=self.run_apk_tools)
            comparison = _compare_inspections(old_inspection, current_inspection)
            session.add(
                EvidenceRecord(
                    event_id=_release_event_id(release.id),
                    evidence_type="apk_comparison",
                    uri=asset_url,
                    description=(
                        f"APK inventory comparison: {previous.version} to {release.version}."
                    ),
                    sha256=current_inspection.sha256,
                    metadata_json={"previous_version": previous.version, "comparison": comparison},
                )
            )
        except Exception as exc:
            limitations.append(f"Cached APK comparison failed ({type(exc).__name__}).")
        return limitations

    async def _process_event_job(
        self,
        factory: sessionmaker[Session],
        job_id: str,
        provider: AIProvider,
        options: RequestOptions,
        dispatcher: NotificationDispatcher | None,
    ) -> None:
        with factory() as session:
            job = session.get(PipelineJob, job_id)
            if job is None or not job.event_id:
                raise CrawlerError("Queued event-analysis job is missing its event reference.")
            analysis_row = session.scalar(
                select(AIAnalysis)
                .where(
                    AIAnalysis.event_id == job.event_id,
                    AIAnalysis.status == "SUCCEEDED",
                )
                .order_by(AIAnalysis.created_at.desc())
                .limit(1)
            )
            if analysis_row is None:
                analysis, analysis_row = await analyze_and_store(
                    session, job.event_id, provider, options=options
                )
            else:
                analysis = AnalysisResponse.model_validate(analysis_row.output_json)
            if dispatcher is not None:
                event = session.get(ChangeEventRecord, job.event_id)
                if event is not None:
                    claims = [
                        (
                            f"• {claim.statement} [{claim.confidence.value}]\n"
                            f"  Evidence: {', '.join(claim.evidence_ids) or 'none'}"
                        )
                        for claim in analysis.claims
                    ]
                    evidence_refs = tuple(
                        dict.fromkeys(
                            evidence_id
                            for claim in analysis.claims
                            for evidence_id in claim.evidence_ids
                        )
                    )[:20]
                    dispatcher.send(
                        session,
                        channel=Channel.INTELLIGENCE,
                        title="AI investigation completed",
                        body=(
                            f"Event: {event.category} · {event.platform}\n"
                            f"Summary: {analysis.summary}\n"
                            + "\n".join(claims or ["No evidence-backed claims were returned."])
                        ),
                        notification_key="ai_analysis_completed",
                        event_id=event.id,
                        source_url=event.current_artifact_ref,
                        evidence_refs=evidence_refs,
                        status="SUCCEEDED",
                        occurred_at=analysis_row.created_at,
                    )

    def _process_release_job(
        self,
        factory: sessionmaker[Session],
        job_id: str,
        dispatcher: NotificationDispatcher | None,
    ) -> bool:
        with factory() as session:
            job = session.get(PipelineJob, job_id)
            if job is None or not job.release_id:
                raise CrawlerError("Queued release-report job is missing its release reference.")
            release = session.get(Release, job.release_id)
            if release is None:
                raise CrawlerError("Queued release no longer exists.")
            previous = _previous_release(session, release)
            report = session.scalar(
                select(ChangelogReport)
                .where(ChangelogReport.release_id == release.id)
                .order_by(ChangelogReport.created_at.desc())
                .limit(1)
            )
            created = report is None
            if report is None:
                generate_release_dna(
                    session, platform=release.platform, version=release.version
                )
                report, limitations = _generate_release_report(session, release, previous)
                session.commit()
                if dispatcher is not None:
                    report_summary = str(report.report_json.get("summary", "No summary available."))
                    dispatcher.send(
                        session,
                        channel=Channel.SYSTEM_LOGS,
                        title="Release report generated",
                        body=(
                            f"Platform: {release.platform}\n"
                            f"Version: {release.version}\n"
                            f"Report status: {report.workflow_status}\n"
                            f"Evidence-backed summary: {report_summary}"
                        ),
                        notification_key="release_report_generated",
                        report_id=report.id,
                        source_url=release.source_url,
                        status="SUCCEEDED",
                        warnings=tuple(limitations),
                    )
                    self._notify_report_generated_for_review(
                        session, dispatcher, release, previous, report, limitations
                    )
            else:
                raw_limitations = report.report_json.get("limitations", [])
                limitations = [item for item in raw_limitations if isinstance(item, str)]
            if report.workflow_status == "AI_ANALYZED":
                ReportWorkflowService().submit_for_review(
                    session, report.id, actor="automatic-pipeline"
                )
            session.commit()
            if dispatcher is not None:
                self._notify_review_desk(
                    session, dispatcher, release, previous, report, limitations
                )
            job.report_id = report.id
            session.commit()
            return created

    def _notify_report_generated_for_review(
        self,
        session: Session,
        dispatcher: NotificationDispatcher,
        release: Release,
        previous: Release | None,
        report: ChangelogReport,
        limitations: Sequence[str],
    ) -> None:
        claims_data = report.report_json.get("claims", [])
        claims: list[str] = []
        references: list[str] = []
        if isinstance(claims_data, list):
            for claim in claims_data:
                if not isinstance(claim, dict):
                    continue
                statement = claim.get("statement")
                evidence_ids = claim.get("evidence_ids", [])
                if not isinstance(statement, str):
                    continue
                confidence = str(claim.get("confidence", "UNKNOWN"))
                refs = [item for item in evidence_ids if isinstance(item, str)] if isinstance(
                    evidence_ids, list
                ) else []
                references.extend(refs)
                claims.append(
                    f"• {statement} [{confidence}]\n  Evidence: {', '.join(refs) or 'none'}"
                )
        body = "\n\n".join(
            (
                f"Comparison: {previous.version if previous else 'previous release unavailable'} "
                f"→ {release.version}",
                str(report.report_json.get("summary", "No summary available.")),
                "Evidence summary:\n" + "\n".join(claims or ["No evidence-backed claims yet."]),
            )
        )
        warnings = tuple(limitations)
        if not report.report_json.get("evidence_sufficient"):
            warnings += ("Evidence is insufficient; approval and public publishing are blocked.",)
        dispatcher.send(
            session,
            channel=Channel.REVIEW_DESK,
            title=f"New release report generated · {release.version}",
            body=body,
            notification_key="report_generated",
            report_id=report.id,
            source_url=release.source_url,
            evidence_refs=tuple(dict.fromkeys(references))[:20],
            status="PENDING",
            warnings=warnings,
        )

    def _notify_review_desk(
        self,
        session: Session,
        dispatcher: NotificationDispatcher,
        release: Release,
        previous: Release | None,
        report: ChangelogReport,
        limitations: Sequence[str],
    ) -> None:
        if report.workflow_status not in {"PENDING_REVIEW", "REJECTED", "APPROVED", "PUBLISHED"}:
            return
        previous_version = previous.version if previous else "previous release unavailable"
        claims = report.report_json.get("claims", [])
        findings: list[str] = []
        references: list[str] = []
        if isinstance(claims, list):
            for claim in claims:
                if not isinstance(claim, dict) or not isinstance(claim.get("statement"), str):
                    continue
                confidence = str(claim.get("confidence", "UNKNOWN"))
                evidence_ids = claim.get("evidence_ids", [])
                evidence_text = (
                    ", ".join(item for item in evidence_ids if isinstance(item, str))
                    if isinstance(evidence_ids, list)
                    else ""
                )
                if isinstance(evidence_ids, list):
                    references.extend(item for item in evidence_ids if isinstance(item, str))
                findings.append(
                    f"• {claim['statement']} [{confidence}]\n  Evidence: {evidence_text or 'none'}"
                )
        body = "\n\n".join(
            (
                f"Comparison: {previous_version} → {release.version}",
                str(report.report_json.get("summary", "No summary available.")),
                "Findings:\n"
                + "\n".join(findings or ["• No evidence-backed findings are available."]),
                "Report views: user-friendly, technical, security, developer.",
            )
        )
        warnings = list(limitations)
        if not report.report_json.get("evidence_sufficient"):
            warnings.append("Evidence is insufficient; approval and public publishing are blocked.")
        dispatcher.send(
            session,
            channel=Channel.REVIEW_DESK,
            title=f"Report submitted for review · {report.id}",
            body=body,
            notification_key="report_submitted_for_review",
            report_id=report.id,
            source_url=release.source_url,
            evidence_refs=tuple(dict.fromkeys(references))[:20],
            warnings=tuple(warnings),
            status="PENDING_REVIEW",
        )


def _build_notification_dispatcher(
    settings: Any, config_dir: Path
) -> NotificationDispatcher | None:
    try:
        return NotificationDispatcher.from_settings(
            settings, load_telegram_config(config_dir)
        )
    except Exception as exc:
        LOGGER.warning(
            "Internal Telegram notifications are unavailable.",
            extra={"error_type": type(exc).__name__},
        )
        return None


def _notify_pipeline(
    factory: sessionmaker[Session],
    dispatcher: NotificationDispatcher | None,
    *,
    run_id: str,
    notification_key: str,
    title: str,
    body: str,
    status: str,
    warnings: tuple[str, ...] = (),
) -> None:
    if dispatcher is None:
        return
    try:
        with factory() as session:
            dispatcher.send(
                session,
                channel=Channel.SYSTEM_LOGS,
                title=title,
                body=body,
                notification_key=notification_key,
                pipeline_run_id=run_id,
                status=status,
                warnings=warnings,
            )
    except Exception as exc:
        LOGGER.warning("Pipeline lifecycle notification was skipped (%s).", type(exc).__name__)


def _notify_collected_events(
    factory: sessionmaker[Session],
    dispatcher: NotificationDispatcher | None,
    cutoff: datetime,
) -> None:
    if dispatcher is None:
        return
    with factory() as session:
        events = list(
            session.scalars(
                select(ChangeEventRecord)
                .where(
                    ChangeEventRecord.created_at >= cutoff,
                    ChangeEventRecord.status != "IGNORED",
                )
                .order_by(ChangeEventRecord.created_at, ChangeEventRecord.id)
            ).all()
        )
        for event in events:
            release_version: str | None = None
            for item in event.added_items:
                if isinstance(item, dict) and isinstance(item.get("version"), str):
                    release_version = item["version"]
                    break
            is_release = event.category.endswith("_RELEASE_DETECTED")
            source = session.get(Source, event.source_id)
            source_title = source.name if source else event.source_id
            title = (
                f"New {event.platform} release {release_version or 'detected'}"
                if is_release
                else f"Source change detected · {source_title}"
            )
            body = (
                f"Platform: {event.platform}\n"
                f"Category: {event.category}\n"
                f"Detected: {_utc(event.detected_at).strftime('%Y-%m-%d %H:%M UTC')}\n"
                f"Added: {len(event.added_items)} · modified: {len(event.modified_items)} · "
                f"removed: {len(event.removed_items)}"
            )
            source_url = event.current_artifact_ref
            if not source_url and event.evidence_refs:
                first_ref = next(
                    (
                        item.removeprefix("evidence:")
                        for item in event.evidence_refs
                        if item.startswith("evidence:")
                    ),
                    None,
                )
                evidence = session.get(EvidenceRecord, first_ref) if first_ref else None
                source_url = evidence.uri if evidence else None
            dispatcher.send(
                session,
                channel=Channel.INTELLIGENCE,
                title=title,
                body=body,
                notification_key="release_detected" if is_release else "source_change_detected",
                event_id=event.id,
                source_url=source_url,
                evidence_refs=tuple(event.evidence_refs[:20]),
                status="INFO",
                occurred_at=event.detected_at,
            )
            suspicious_paths = _security_relevant_paths(event)
            if suspicious_paths:
                dispatcher.send(
                    session,
                    channel=Channel.WATCHTOWER,
                    title="Potentially security-relevant source change",
                    body=(
                        f"Platform: {event.platform}\n"
                        f"Matched paths: {', '.join(suspicious_paths[:10])}\n"
                        "This path-based signal requires human verification and does not establish "
                        "a vulnerability."
                    ),
                    notification_key="suspicious_source_change",
                    event_id=event.id,
                    source_url=source_url,
                    evidence_refs=tuple(event.evidence_refs[:20]),
                    status="WARNING",
                    warnings=("Path indicators alone do not confirm a security issue.",),
                    occurred_at=event.detected_at,
                )


def _security_relevant_paths(event: ChangeEventRecord) -> list[str]:
    security_terms = (
        "security",
        "crypto",
        "certificate",
        "tls",
        "signing",
        "keystore",
        "permission",
        "androidmanifest.xml",
        "info.plist",
        "network_security_config",
        "auth",
    )
    values = [*event.added_items, *event.modified_items, *event.removed_items]
    paths: set[str] = set()

    def visit(value: Any, *, path_field: bool = False) -> None:
        if isinstance(value, str):
            if path_field and any(term in value.casefold() for term in security_terms):
                paths.add(value[:240])
            return
        if isinstance(value, dict):
            for key, child in value.items():
                visit(child, path_field=key.casefold() in {"path", "filename", "file"})
            return
        if isinstance(value, list):
            for child in value:
                visit(child, path_field=path_field)

    for value in values:
        visit(value)
    return sorted(paths)


def _configured_previous_release_query(session: Session, release: Release) -> Release | None:
    release_time = release.released_at or release.created_at
    query = select(Release).where(
        Release.platform == release.platform,
        func.coalesce(Release.released_at, Release.created_at) < release_time,
    )
    if release.source_id:
        query = query.where(Release.source_id == release.source_id)
    return session.scalar(
        query.order_by(func.coalesce(Release.released_at, Release.created_at).desc()).limit(1)
    )


def _previous_release(session: Session, release: Release) -> Release | None:
    return _configured_previous_release_query(session, release)


def _new_releases(session: Session, cutoff: datetime) -> list[Release]:
    return list(
        session.scalars(
            select(Release)
            .where(Release.platform.in_(("android", "ios")), Release.created_at >= cutoff)
            .order_by(
                func.coalesce(Release.released_at, Release.created_at).desc(),
                Release.created_at.desc(),
            )
        )
        .all()
    )


def _release_event_id(release_id: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"nicegram-crawler:release:{release_id}"))


def _ensure_release_event(
    session: Session,
    release: Release,
    previous: Release | None,
    limitations: Sequence[str],
) -> ChangeEventRecord:
    event_id = _release_event_id(release.id)
    existing = session.get(ChangeEventRecord, event_id)
    if existing is not None:
        return existing
    if not release.source_id:
        raise CrawlerError("Release metadata has no source association.")
    platform_label = release.platform.upper()
    source = session.get(Source, release.source_id)
    source_type = (
        "github" if source and source.collector_type == "github_repository"
        else source.collector_type if source
        else "release"
    )
    evidence: list[EvidenceRecord] = [
        EvidenceRecord(
            event_id=event_id,
            evidence_type=f"{source_type}_release_metadata",
            uri=release.source_url,
            description=f"Official {platform_label} release metadata for {release.version}.",
            sha256=release.commit_sha,
            metadata_json={
                "version": release.version,
                "published_at": release.released_at.isoformat() if release.released_at else None,
                "release_url": release.source_url,
                "release_name": release.metadata_json.get("name"),
                "prerelease": release.metadata_json.get("prerelease"),
                "release_details": release.metadata_json,
            },
        )
    ]
    if release.artifact_url or release.artifact_sha256 or release.artifact_size is not None:
        artifact_size = release.artifact_size if release.artifact_size is not None else "unknown"
        evidence.append(
            EvidenceRecord(
                event_id=event_id,
                evidence_type="artifact_metadata",
                uri=release.artifact_url,
                description=(
                    f"Official {platform_label} artifact metadata for {release.version}: "
                    f"SHA-256={release.artifact_sha256 or 'not supplied'}, "
                    f"size={artifact_size} bytes."
                ),
                sha256=release.artifact_sha256,
                metadata_json={
                    "artifact_url": release.artifact_url,
                    "sha256": release.artifact_sha256,
                    "size_bytes": release.artifact_size,
                },
            )
        )
    event = ChangeEventRecord(
        id=event_id,
        dedupe_key=hashlib.sha256(f"release:{release.id}".encode()).hexdigest(),
        source_id=release.source_id,
        platform=release.platform,
        category=f"{platform_label}_RELEASE_DETECTED",
        detected_at=release.released_at or release.created_at,
        previous_sha256=previous.artifact_sha256 if previous else None,
        current_sha256=release.artifact_sha256,
        added_items=[{"path": "release", "version": release.version, "url": release.source_url}],
        modified_items=[],
        removed_items=[],
        evidence_refs=[f"evidence:{item.id}" for item in evidence],
        status="DETECTED",
    )
    session.add(event)
    session.flush()
    session.add_all(evidence)
    for limitation in limitations:
        session.add(
            EvidenceRecord(
                event_id=event_id,
                evidence_type="analysis_limitation",
                uri=release.source_url,
                description=limitation,
                metadata_json={"limitation": limitation},
            )
        )
    session.flush()
    event.evidence_refs = [f"evidence:{item.id}" for item in evidence]
    return event


def _add_release_limitations(
    session: Session, release: Release, limitations: Sequence[str]
) -> None:
    event_id = _release_event_id(release.id)
    existing = set(
        session.scalars(
            select(EvidenceRecord.description).where(
                EvidenceRecord.event_id == event_id,
                EvidenceRecord.evidence_type == "analysis_limitation",
            )
        ).all()
    )
    for limitation in dict.fromkeys(limitations):
        if limitation in existing:
            continue
        session.add(
            EvidenceRecord(
                event_id=event_id,
                evidence_type="analysis_limitation",
                uri=release.source_url,
                description=limitation,
                metadata_json={"limitation": limitation},
            )
        )
        existing.add(limitation)
    session.flush()
    event = session.get(ChangeEventRecord, event_id)
    if event is not None:
        evidence_ids = list(
            session.scalars(
                select(EvidenceRecord.id).where(EvidenceRecord.event_id == event_id)
            ).all()
        )
        event.evidence_refs = [f"evidence:{evidence_id}" for evidence_id in evidence_ids]
        session.flush()


def _enqueue_recent_event_jobs(session: Session, cutoff: datetime) -> int:
    events = session.scalars(
        select(ChangeEventRecord).where(
            ChangeEventRecord.created_at >= cutoff,
            ChangeEventRecord.status != "IGNORED",
        )
    ).all()
    count = 0
    for event in events:
        succeeded = session.scalar(
            select(AIAnalysis.id).where(
                AIAnalysis.event_id == event.id,
                AIAnalysis.status == "SUCCEEDED",
            )
        )
        if succeeded:
            continue
        count += int(
            _enqueue_job(
                session,
                job_key=f"event-analysis:{event.id}",
                kind=EVENT_ANALYSIS,
                event_id=event.id,
            )
        )
    return count


def _enqueue_job(
    session: Session,
    *,
    job_key: str,
    kind: str,
    event_id: str | None = None,
    release_id: str | None = None,
) -> bool:
    existing = session.scalar(select(PipelineJob.id).where(PipelineJob.job_key == job_key))
    if existing:
        return False
    session.add(
        PipelineJob(
            job_key=job_key,
            kind=kind,
            event_id=event_id,
            release_id=release_id,
            status="PENDING",
            attempt_count=0,
            available_at=utc_now(),
        )
    )
    session.flush()
    return True


def _claim_next_job(session: Session, *, provider_available: bool) -> PipelineJob | None:
    now = utc_now()
    exhausted = session.execute(
        update(PipelineJob)
        .where(
            PipelineJob.status == "RUNNING",
            PipelineJob.lease_expires_at <= now,
            PipelineJob.attempt_count >= MAX_JOB_ATTEMPTS,
        )
        .values(
            status="FAILED",
            completed_at=now,
            lease_expires_at=None,
            error_summary="Worker lease expired after the retry limit was reached.",
        )
    )
    if int(getattr(exhausted, "rowcount", 0) or 0) > 0:
        session.commit()
    due = or_(
        (PipelineJob.status == "PENDING")
        & (PipelineJob.available_at <= now)
        & (PipelineJob.attempt_count < MAX_JOB_ATTEMPTS),
        (PipelineJob.status == "RUNNING")
        & (PipelineJob.lease_expires_at <= now)
        & (PipelineJob.attempt_count < MAX_JOB_ATTEMPTS),
    )
    order = case((PipelineJob.kind == EVENT_ANALYSIS, 0), else_=1)
    candidates = session.scalars(
        select(PipelineJob).where(due).order_by(order, PipelineJob.created_at).limit(100)
    ).all()
    for job in candidates:
        if job.kind == EVENT_ANALYSIS and not provider_available:
            continue
        if job.kind == RELEASE_REPORT and not _release_analysis_ready(session, job.release_id):
            continue
        job.status = "RUNNING"
        job.attempt_count += 1
        job.lease_expires_at = now + timedelta(seconds=JOB_LEASE_SECONDS)
        job.error_summary = None
        session.flush()
        return job
    return None


def _release_analysis_ready(session: Session, release_id: str | None) -> bool:
    if not release_id:
        return False
    release = session.get(Release, release_id)
    if release is None:
        return True
    event_ids = [event.id for event in _events_for_release_interval(session, release)]
    if not event_ids:
        return True
    pending = session.scalar(
        select(func.count())
        .select_from(PipelineJob)
        .where(
            PipelineJob.kind == EVENT_ANALYSIS,
            PipelineJob.event_id.in_(event_ids),
            PipelineJob.status.in_(("PENDING", "RUNNING", "FAILED")),
        )
    )
    return not pending


def _events_for_release_interval(session: Session, release: Release) -> list[ChangeEventRecord]:
    current_at = release.released_at or release.created_at
    previous = _previous_release(session, release)
    lower_bound = previous.released_at or previous.created_at if previous else None
    report_job_created_at = session.scalar(
        select(PipelineJob.created_at)
        .where(PipelineJob.kind == RELEASE_REPORT, PipelineJob.release_id == release.id)
        .order_by(PipelineJob.created_at)
        .limit(1)
    )
    cycle_start = release.created_at
    cycle_end = report_job_created_at or utc_now()
    date_range = ChangeEventRecord.detected_at <= current_at
    if lower_bound:
        date_range = and_(date_range, ChangeEventRecord.detected_at > lower_bound)
    same_crawl_cycle = and_(
        ChangeEventRecord.created_at >= cycle_start,
        ChangeEventRecord.created_at <= cycle_end,
    )
    query = select(ChangeEventRecord).where(
        ChangeEventRecord.platform == release.platform,
        ChangeEventRecord.source_id == release.source_id,
        ChangeEventRecord.status != "IGNORED",
        or_(date_range, same_crawl_cycle, ChangeEventRecord.id == _release_event_id(release.id)),
    )
    return list(session.scalars(query).all())


def _enqueue_release_event_jobs(session: Session, release: Release) -> int:
    count = 0
    for event in _events_for_release_interval(session, release):
        succeeded = session.scalar(
            select(AIAnalysis.id).where(
                AIAnalysis.event_id == event.id,
                AIAnalysis.status == "SUCCEEDED",
            )
        )
        if succeeded:
            continue
        count += int(
            _enqueue_job(
                session,
                job_key=f"event-analysis:{event.id}",
                kind=EVENT_ANALYSIS,
                event_id=event.id,
            )
        )
    return count


def _finish_job(factory: sessionmaker[Session], job_id: str, *, status: str) -> None:
    with factory() as session:
        job = session.get(PipelineJob, job_id)
        if job is None:
            return
        job.status = status
        job.lease_expires_at = None
        job.error_summary = None
        job.completed_at = utc_now()
        session.commit()


def _fail_job(factory: sessionmaker[Session], job_id: str, error: str) -> None:
    with factory() as session:
        job = session.get(PipelineJob, job_id)
        if job is None:
            return
        job.error_summary = error[:1000]
        job.lease_expires_at = None
        if job.attempt_count >= MAX_JOB_ATTEMPTS:
            job.status = "FAILED"
            job.completed_at = utc_now()
        else:
            job.status = "PENDING"
            job.available_at = utc_now() + timedelta(
                seconds=min(3_600, 30 * 2 ** max(0, job.attempt_count - 1))
            )
        session.commit()


def _job_counts(factory: sessionmaker[Session]) -> tuple[int, int]:
    with factory() as session:
        pending = (
            session.scalar(
                select(func.count())
                .select_from(PipelineJob)
                .where(PipelineJob.status.in_(("PENDING", "RUNNING")))
            )
            or 0
        )
        failed = (
            session.scalar(
                select(func.count()).select_from(PipelineJob).where(PipelineJob.status == "FAILED")
            )
            or 0
        )
    return int(pending), int(failed)


def _start_pipeline_run(session: Session, run_id: str) -> datetime:
    now = utc_now()
    session.execute(
        update(PipelineJob)
        .where(
            PipelineJob.status == "RUNNING",
            PipelineJob.attempt_count < MAX_JOB_ATTEMPTS,
        )
        .values(
            status="PENDING",
            available_at=now,
            lease_expires_at=None,
            error_summary="Previous worker stopped; queued job will be replayed.",
        )
    )
    session.execute(
        update(PipelineJob)
        .where(
            PipelineJob.status == "RUNNING",
            PipelineJob.attempt_count >= MAX_JOB_ATTEMPTS,
        )
        .values(
            status="FAILED",
            completed_at=now,
            lease_expires_at=None,
            error_summary="Previous worker stopped after the retry limit was reached.",
        )
    )
    unfinished = list(
        session.scalars(
            select(PipelineRun)
            .where(PipelineRun.status == "RUNNING")
            .order_by(PipelineRun.started_at)
        ).all()
    )
    cutoff = min((_utc(item.started_at) for item in unfinished), default=None)
    for item in unfinished:
        item.status = "FAILED"
        item.completed_at = now
        item.error_summary = (
            "Previous worker stopped before completing; queued work will be replayed."
        )
    if cutoff is None:
        latest = session.scalar(
            select(PipelineRun)
            .where(PipelineRun.status.in_(("SUCCEEDED", "PARTIAL")))
            .order_by(PipelineRun.completed_at.desc())
            .limit(1)
        )
        cutoff = _utc(latest.completed_at) if latest and latest.completed_at else now
    session.add(
        PipelineRun(
            id=run_id,
            status="RUNNING",
            started_at=now,
            summary_json={"replay_since": cutoff.isoformat()},
        )
    )
    session.commit()
    return cutoff


def _finish_pipeline_run(
    factory: sessionmaker[Session],
    run_id: str,
    status: str,
    summary: dict[str, Any],
    error: str | None,
) -> None:
    with factory() as session:
        run = session.get(PipelineRun, run_id)
        if run is None:
            return
        run.status = status
        run.completed_at = utc_now()
        run.summary_json = summary
        run.error_summary = error
        session.commit()


def _acquire_lease(session: Session, owner_id: str) -> bool:
    now = utc_now()
    expires = now + timedelta(seconds=JOB_LEASE_SECONDS)
    result = session.execute(
        update(PipelineLease)
        .where(PipelineLease.id == LEASE_ID, PipelineLease.expires_at <= now)
        .values(owner_id=owner_id, expires_at=expires, updated_at=now)
    )
    if int(getattr(result, "rowcount", 0) or 0) == 1:
        session.commit()
        return True
    lease = session.get(PipelineLease, LEASE_ID)
    if lease is not None:
        session.rollback()
        return False
    session.add(PipelineLease(id=LEASE_ID, owner_id=owner_id, expires_at=expires, updated_at=now))
    try:
        session.commit()
        return True
    except IntegrityError:
        session.rollback()
        return False


def _renew_lease(factory: sessionmaker[Session], owner_id: str) -> None:
    with factory() as session:
        result = session.execute(
            update(PipelineLease)
            .where(PipelineLease.id == LEASE_ID, PipelineLease.owner_id == owner_id)
            .values(
                expires_at=utc_now() + timedelta(seconds=JOB_LEASE_SECONDS), updated_at=utc_now()
            )
        )
        if int(getattr(result, "rowcount", 0) or 0) != 1:
            session.rollback()
            raise PipelineBusyError("Automatic pipeline lost its database worker lease.")
        session.commit()


async def _lease_heartbeat(factory: sessionmaker[Session], owner_id: str) -> None:
    """Keep a long crawl or artifact analysis from losing its single-worker lease."""
    interval = max(1, JOB_LEASE_SECONDS // 3)
    while True:
        await asyncio.sleep(interval)
        await asyncio.to_thread(_renew_lease, factory, owner_id)


def _release_lease(factory: sessionmaker[Session], owner_id: str) -> None:
    with factory() as session:
        session.query(PipelineLease).filter(
            PipelineLease.id == LEASE_ID, PipelineLease.owner_id == owner_id
        ).delete(synchronize_session=False)
        session.commit()


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _generate_release_report(
    session: Session, release: Release, previous: Release | None
) -> tuple[ChangelogReport, list[str]]:
    events = _events_for_release_interval(session, release)
    event_ids = [event.id for event in events]
    analyses = (
        list(
            session.scalars(
                select(AIAnalysis).where(
                    AIAnalysis.event_id.in_(event_ids), AIAnalysis.status == "SUCCEEDED"
                )
            ).all()
        )
        if event_ids
        else []
    )
    claims: list[Any] = []
    evidence_by_id: dict[str, EvidenceItem] = {}
    for analysis_row in analyses:
        if not isinstance(analysis_row.output_json, dict):
            continue
        parsed = AnalysisResponse.model_validate(analysis_row.output_json)
        claims.extend(
            claim.model_copy(update={"claim_id": f"{analysis_row.event_id}:{claim.claim_id}"})
            for claim in parsed.claims
        )
        evidence_by_id.update({item.id: item for item in parsed.evidence})
    limitations = [
        f"Analysis covers configured {release.platform} sources and stored evidence "
        "between the selected versions.",
        "AI conclusions are evidence-linked interpretations, not independent verification.",
    ]
    release_event = session.get(ChangeEventRecord, _release_event_id(release.id))
    if release_event is not None:
        records = list(
            session.scalars(
                select(EvidenceRecord).where(EvidenceRecord.event_id == release_event.id)
            ).all()
        )
        limitations.extend(
            record.description
            for record in records
            if record.evidence_type == "analysis_limitation"
        )
        for record in records:
            if record.evidence_type not in {"apk_inspection", "apk_comparison"}:
                continue
            evidence_by_id[record.id] = _evidence_item_from_record(record)
    response = AnalysisResponse(
        summary=(
            f"Stored analyses associated with {len(event_ids)} "
            f"{release.platform} release event(s)."
        ),
        claims=claims,
        evidence=list(evidence_by_id.values()),
    )
    artifacts = generate_changelog(
        previous.version if previous else "previous evidence unavailable",
        release.version,
        response,
        previous_url=previous.source_url if previous else None,
        current_url=release.source_url,
        platform=release.platform,
        limitations=limitations,
    )
    report = persist_changelog(session, release.id, previous.id if previous else None, artifacts)
    return report, limitations


def _evidence_item_from_record(record: EvidenceRecord) -> EvidenceItem:
    metadata = record.metadata_json
    if "patch" in metadata:
        excerpt = str(metadata.get("patch", ""))[:6_000]
    elif "apk_inspection" in metadata:
        excerpt = json.dumps(metadata["apk_inspection"], ensure_ascii=False, sort_keys=True)[:6_000]
    elif "comparison" in metadata:
        excerpt = json.dumps(metadata, ensure_ascii=False, sort_keys=True)[:6_000]
    else:
        excerpt = json.dumps(metadata, ensure_ascii=False, sort_keys=True)[:6_000]
    return EvidenceItem(
        id=record.id,
        description=record.description,
        source_uri=record.uri,
        sha256=record.sha256,
        excerpt=excerpt,
        kind=record.evidence_type,
    )


def _normalize_sha256(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.lower().removeprefix("sha256:")
    if len(normalized) != 64 or any(
        character not in "0123456789abcdef" for character in normalized
    ):
        return None
    return normalized


def _inspection_summary(inspection: APKInspection) -> dict[str, Any]:
    return {
        "sha256": inspection.sha256,
        "size_bytes": inspection.size_bytes,
        "package_name": inspection.package_name,
        "version_name": inspection.version_name,
        "version_code": inspection.version_code,
        "manifest_format": inspection.manifest_format,
        "manifest_permissions": list(inspection.manifest_permissions),
        "resource_files": list(inspection.resource_files[:500]),
        "resource_file_count": len(inspection.resource_files),
        "asset_files": list(inspection.asset_files[:500]),
        "asset_file_count": len(inspection.asset_files),
        "dex_files": list(inspection.dex_files),
        "native_libraries": list(inspection.native_libraries),
        "signing_certificate_sha256": inspection.signing_certificate_sha256,
        "available_tools": sorted(name for name, path in inspection.tools.items() if path),
        "tool_output": inspection.tool_output or {},
    }


def _compare_inspections(previous: APKInspection, current: APKInspection) -> dict[str, Any]:
    def difference(old: Sequence[str], new: Sequence[str]) -> dict[str, list[str]]:
        old_set, new_set = set(old), set(new)
        return {"added": sorted(new_set - old_set), "removed": sorted(old_set - new_set)}

    return {
        "previous_sha256": previous.sha256,
        "current_sha256": current.sha256,
        "permissions": difference(previous.manifest_permissions, current.manifest_permissions),
        "resources": difference(previous.resource_files, current.resource_files),
        "dex_files": difference(previous.dex_files, current.dex_files),
        "native_libraries": difference(previous.native_libraries, current.native_libraries),
        "package_name_changed": previous.package_name != current.package_name,
        "version_name": {"previous": previous.version_name, "current": current.version_name},
        "version_code": {"previous": previous.version_code, "current": current.version_code},
        "signing_certificate_changed": (
            previous.signing_certificate_sha256 != current.signing_certificate_sha256
            if previous.signing_certificate_sha256 and current.signing_certificate_sha256
            else None
        ),
    }


def retry_failed_jobs(database_url: str) -> int:
    engine = create_database_engine(database_url)
    factory = create_session_factory(engine)
    try:
        with factory() as session:
            result = session.execute(
                update(PipelineJob)
                .where(PipelineJob.status == "FAILED")
                .values(
                    status="PENDING",
                    attempt_count=0,
                    available_at=utc_now(),
                    lease_expires_at=None,
                    error_summary=None,
                    completed_at=None,
                )
            )
            session.commit()
            return int(getattr(result, "rowcount", 0) or 0)
    finally:
        engine.dispose()


def pipeline_status(database_url: str) -> dict[str, Any]:
    engine = create_database_engine(database_url)
    factory = create_session_factory(engine)
    try:
        with factory() as session:
            latest = session.scalar(
                select(PipelineRun).order_by(PipelineRun.started_at.desc()).limit(1)
            )
            statuses = session.execute(
                select(PipelineJob.status, func.count()).group_by(PipelineJob.status)
            ).all()
            usage = session.execute(
                select(
                    func.coalesce(func.sum(AIAnalysis.prompt_tokens), 0),
                    func.coalesce(func.sum(AIAnalysis.completion_tokens), 0),
                    func.coalesce(func.sum(AIAnalysis.cost_usd), 0),
                ).where(AIAnalysis.provider == "openai_compatible")
            ).one()
            return {
                "latest": latest,
                "job_counts": {str(status): int(count) for status, count in statuses},
                "prompt_tokens": int(usage[0] or 0),
                "completion_tokens": int(usage[1] or 0),
                "cost_usd": usage[2],
            }
    finally:
        engine.dispose()
