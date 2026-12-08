"""Operational CLI for monitoring, evidence analysis, and safe publication."""

import asyncio
import json
import logging
import signal
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn

import typer
from alembic import command
from alembic.config import Config
from rich.console import Console
from rich.table import Table
from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import SQLAlchemyError

from nicegram_crawler import __version__
from nicegram_crawler.core.config import (
    load_runtime_settings,
    load_telegram_config,
    validate_config,
)
from nicegram_crawler.core.exceptions import CrawlerError
from nicegram_crawler.core.logging import configure_logging
from nicegram_crawler.database.backup import (
    backup_sqlite_database,
    create_recovery_backup,
    restore_recovery_backup,
    verify_recovery_backup,
)
from nicegram_crawler.database.models import (
    AIAnalysis,
    ChangeEventRecord,
    ChangelogReport,
    Crawl,
    FeatureObservation,
    IntelligenceQuery,
    ParitySnapshot,
    Release,
    ReleaseDNAProfile,
    ReportWorkflowEvent,
    SecurityFinding,
    Snapshot,
    Source,
)
from nicegram_crawler.database.session import create_database_engine, create_session_factory
from nicegram_crawler.intelligence.changelog import generate_changelog, persist_changelog
from nicegram_crawler.intelligence.evidence import AnalysisResponse, EvidenceItem, validate_analysis
from nicegram_crawler.intelligence.history import (
    compare_feature_parity,
    compare_release_dna,
    feature_history,
    generate_release_dna,
    list_security_findings,
    record_feature_observation,
    record_security_finding,
    search_intelligence,
)
from nicegram_crawler.intelligence.investigation import analyze_and_store
from nicegram_crawler.intelligence.providers import create_provider
from nicegram_crawler.intelligence.providers.base import RequestOptions
from nicegram_crawler.intelligence.review import ReportWorkflowService
from nicegram_crawler.intelligence.search import synthesize_search_query
from nicegram_crawler.intelligence.security_advisories import sync_android_cargo_lockfile
from nicegram_crawler.monitoring import CrawlEngine
from nicegram_crawler.monitoring.apk import cleanup_download, download_official_apk, inspect_apk
from nicegram_crawler.notifications.dispatch import NotificationDispatcher
from nicegram_crawler.notifications.formatter import format_channel_message
from nicegram_crawler.notifications.publisher import (
    PublicationService,
    RetryPolicy,
    TelegramPublisher,
)
from nicegram_crawler.notifications.routing import Channel, ChannelRouter

PROJECT_ROOT = Path(__file__).resolve().parents[3]
console = Console()
LOGGER = logging.getLogger(__name__)
app = typer.Typer(no_args_is_help=True, help="Nicegram Crawler foundation and operations CLI.")
config_app = typer.Typer(no_args_is_help=True, help="Validate project configuration.")
db_app = typer.Typer(no_args_is_help=True, help="Database migration and status commands.")
crawl_app = typer.Typer(no_args_is_help=True, help="Inspect crawl history.")
sources_app = typer.Typer(no_args_is_help=True, help="Inspect configured monitoring sources.")
snapshots_app = typer.Typer(no_args_is_help=True, help="Inspect immutable snapshots.")
events_app = typer.Typer(no_args_is_help=True, help="Inspect change events.")
releases_app = typer.Typer(no_args_is_help=True, help="Inspect and compare known Android releases.")
ai_app = typer.Typer(no_args_is_help=True, help="Investigate events and generate release reports.")
telegram_app = typer.Typer(
    no_args_is_help=True, help="Test or publish through the centralized bot."
)
reports_app = typer.Typer(no_args_is_help=True, help="Review and approve generated changelogs.")
backup_app = typer.Typer(no_args_is_help=True, help="Create and verify isolated recovery backups.")
apk_app = typer.Typer(no_args_is_help=True, help="Safely inspect official APK artifacts.")
scheduler_app = typer.Typer(
    no_args_is_help=True, help="Run or inspect the automatic release-intelligence pipeline."
)
dna_app = typer.Typer(
    no_args_is_help=True, help="Generate and compare stored Release DNA profiles."
)
features_app = typer.Typer(
    no_args_is_help=True, help="Record and inspect evidence-backed feature history."
)
security_app = typer.Typer(
    no_args_is_help=True, help="Record and inspect evidence-backed security findings."
)
parity_app = typer.Typer(
    no_args_is_help=True, help="Compare observed feature history across platforms."
)
search_app = typer.Typer(
    no_args_is_help=True, help="Search persisted releases, events, and evidence."
)
app.add_typer(config_app, name="config")
app.add_typer(db_app, name="db")
app.add_typer(crawl_app, name="crawl")
app.add_typer(sources_app, name="sources")
app.add_typer(snapshots_app, name="snapshots")
app.add_typer(events_app, name="events")
app.add_typer(releases_app, name="releases")
app.add_typer(ai_app, name="ai")
app.add_typer(telegram_app, name="telegram")
app.add_typer(reports_app, name="reports")
app.add_typer(backup_app, name="backup")
app.add_typer(apk_app, name="apk")
app.add_typer(scheduler_app, name="scheduler")
app.add_typer(dna_app, name="dna")
app.add_typer(features_app, name="features")
app.add_typer(security_app, name="security")
app.add_typer(parity_app, name="parity")
app.add_typer(search_app, name="search")
Limit = Annotated[int, typer.Option(min=1, max=500, help="Maximum rows to show.")]


def _fail(message: str) -> NoReturn:
    console.print(f"[red]Error:[/red] {message}")
    raise typer.Exit(code=1)


def _channel_from_name(value: str) -> Channel:
    try:
        return Channel(value.strip().lower())
    except ValueError:
        allowed = ", ".join(channel.value for channel in Channel)
        _fail(f"Unknown Telegram channel. Choose one of: {allowed}.")


def _engine() -> Engine:
    try:
        return create_database_engine(load_runtime_settings().database_url)
    except CrawlerError as exc:
        _fail(str(exc))


def _internal_notification_dispatcher() -> NotificationDispatcher | None:
    try:
        settings = load_runtime_settings()
        config = load_telegram_config()
        return NotificationDispatcher.from_settings(settings, config)
    except Exception as exc:
        LOGGER.warning(
            "Internal Telegram notifications are unavailable (%s).", type(exc).__name__
        )
        return None


def _notify_review_decision(
    session: Any,
    report: ChangelogReport,
    *,
    outcome: Literal["APPROVED", "REJECTED"],
    actor: str,
    reason: str,
) -> None:
    dispatcher = _internal_notification_dispatcher()
    if dispatcher is None:
        return
    try:
        workflow_event = session.scalar(
            select(ReportWorkflowEvent)
            .where(
                ReportWorkflowEvent.report_id == report.id,
                ReportWorkflowEvent.to_status == outcome,
            )
            .order_by(ReportWorkflowEvent.occurred_at.desc(), ReportWorkflowEvent.id.desc())
            .limit(1)
        )
        if workflow_event is None:
            return
        release = session.get(Release, report.release_id)
        dispatcher.send(
            session,
            channel=Channel.REVIEW_DESK,
            title=f"Report {outcome.lower()} · {report.id}",
            body=(
                f"Decision: {outcome}\n"
                f"Release: {release.version if release else 'unknown'}\n"
                f"Reviewer: {actor}\n"
                f"Reason: {reason}"
            ),
            notification_key=f"review_decision:{workflow_event.id}",
            report_id=report.id,
            source_url=release.source_url if release else None,
            status=outcome,
            occurred_at=workflow_event.occurred_at,
        )
    except Exception as exc:
        LOGGER.warning("Review decision notification was skipped (%s).", type(exc).__name__)


@app.command()
def version() -> None:
    """Print the installed package version."""
    console.print(f"Nicegram Crawler [bold]{__version__}[/bold]")


@config_app.command("validate")
def config_validate(
    config_dir: Annotated[
        Path, typer.Option(help="Directory containing crawler.yml, sources.yml, and ai.yml.")
    ] = Path("config"),
) -> None:
    """Validate YAML configuration without displaying secret settings."""
    try:
        crawler, sources, ai = validate_config(config_dir)
        telegram = load_telegram_config(config_dir)
        console.print(
            f"[green]Valid[/green] · project={crawler.project.name} "
            f"· sources={len(sources.sources)} · AI provider="
            f"{'configured' if ai.provider else 'not selected'} · Telegram={telegram.mode}"
        )
    except CrawlerError as exc:
        _fail(str(exc))


@db_app.command("migrate")
def db_migrate() -> None:
    """Apply all database migrations to the configured database."""
    config_path = PROJECT_ROOT / "alembic.ini"
    if not config_path.exists():
        _fail(f"Alembic configuration is missing: {config_path}")
    try:
        database_url = load_runtime_settings().database_url
        backup_path = backup_sqlite_database(database_url)
        if backup_path is not None:
            console.print(f"SQLite backup created: {backup_path}")
        command.upgrade(Config(str(config_path)), "head")
    except Exception:
        _fail("Database migration failed. Check database configuration and migration logs.")
    console.print("[green]Database migrations applied.[/green]")


@db_app.command("status")
def db_status() -> None:
    """Show database connectivity, schema tables, and current migration revision."""
    engine = _engine()
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        names = set(inspect(engine).get_table_names())
        revision = "not migrated"
        if "alembic_version" in names:
            with engine.connect() as connection:
                revision = str(
                    connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
                )
        console.print(
            f"Database: [green]reachable[/green]\nMigration: {revision}\nTables: {len(names)}"
        )
    except SQLAlchemyError:
        _fail("Database status failed. Check database configuration and permissions.")
    finally:
        engine.dispose()


@backup_app.command("create")
def backup_create(
    config_dir: Annotated[Path, typer.Option(help="Configuration directory.")] = Path("config"),
    backup_dir: Annotated[
        Path, typer.Option(help="Output directory for private backup archives.")
    ] = Path("backups"),
    retention_count: Annotated[int, typer.Option(min=1, max=365)] = 14,
) -> None:
    """Create a verified SQLite, evidence snapshot, and sanitized configuration archive."""
    try:
        crawler, _, _ = validate_config(config_dir)
        snapshot_dir = crawler.storage.snapshot_dir
        if not snapshot_dir.is_absolute():
            snapshot_dir = PROJECT_ROOT / snapshot_dir
        archive = create_recovery_backup(
            load_runtime_settings(config_dir).database_url,
            snapshot_dir=snapshot_dir,
            config_dir=config_dir,
            backup_dir=backup_dir,
            retention_count=retention_count,
        )
        result = verify_recovery_backup(archive)
    except Exception as exc:
        _fail(f"Recovery backup could not be created or verified ({type(exc).__name__}).")
    console.print(
        f"Recovery archive verified · {archive} · files={result['file_count']} · "
        f"database integrity={result['sqlite_integrity']} · secrets included=no"
    )


@backup_app.command("verify")
def backup_verify(archive: Path) -> None:
    """Verify archive and member checksums, then run SQLite integrity_check."""
    try:
        result = verify_recovery_backup(archive)
    except Exception as exc:
        _fail(f"Recovery backup verification failed ({type(exc).__name__}).")
    console.print(
        f"Verified · files={result['file_count']} · bytes={result['total_size_bytes']} · "
        f"database integrity={result['sqlite_integrity']} · "
        f"archive SHA-256={result['archive_sha256']}"
    )


@backup_app.command("restore")
def backup_restore(archive: Path, target_dir: Path) -> None:
    """Restore only into an empty isolated directory outside the live data directory."""
    target = target_dir.resolve()
    live_data = (PROJECT_ROOT / "data").resolve()
    if target == live_data or target.is_relative_to(live_data):
        _fail("Restore target must be isolated from the application's live data directory.")
    current_url = make_url(load_runtime_settings().database_url)
    if current_url.get_backend_name() == "sqlite" and current_url.database:
        current_db = Path(current_url.database)
        if not current_db.is_absolute():
            current_db = PROJECT_ROOT / current_db
        if target == current_db.resolve().parent:
            _fail("Restore target cannot be the configured live database directory.")
    try:
        restored_db = restore_recovery_backup(archive, target)
    except Exception as exc:
        _fail(f"Isolated restore failed ({type(exc).__name__}).")
    console.print(f"Isolated restore verified · {restored_db}")


@crawl_app.command("list")
def crawl_list(limit: Limit = 50) -> None:
    """List the most recent crawl records."""
    _show_rows(
        Crawl,
        limit,
        (
            ("ID", "id"),
            ("Source", "source_id"),
            ("Status", "status"),
            ("Started UTC", "started_at"),
        ),
        order_by="started_at",
    )


@crawl_app.command("history")
def crawl_history(limit: Limit = 50) -> None:
    """Alias for recent crawl history."""
    crawl_list(limit)


@crawl_app.command("run")
def crawl_run(
    force: Annotated[
        bool, typer.Option(help="Ignore the configured per-source poll interval.")
    ] = False,
    platform: Annotated[
        Literal["android", "ios", "all"],
        typer.Option(help="Limit collection to one platform or collect all configured sources."),
    ] = "all",
    config_dir: Annotated[Path, typer.Option(help="Configuration directory.")] = Path("config"),
) -> None:
    """Collect enabled Android and/or iOS sources and persist evidence."""
    try:
        result = asyncio.run(CrawlEngine(config_dir).run(force=force, platform=platform))
    except Exception as exc:
        if isinstance(exc, CrawlerError):
            _fail(str(exc))
        _fail(f"Crawl run could not complete ({type(exc).__name__}). Run `db migrate` first.")
    console.print(
        f"Run [bold]{result.run_id}[/bold] · sources={result.total_sources} · "
        f"succeeded={result.succeeded} · failed={result.failed} · "
        f"skipped={result.skipped} · changes={result.changes}"
    )


@crawl_app.command("status")
def crawl_status() -> None:
    """Summarize the latest persisted crawl outcomes."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            rows = session.execute(select(Crawl.status, func.count()).group_by(Crawl.status)).all()
            latest = session.scalar(select(Crawl).order_by(Crawl.started_at.desc()).limit(1))
        if not rows:
            console.print("No crawl runs have been recorded.")
            return
        for status, count in rows:
            console.print(f"{status}: {count}")
        if latest:
            console.print(f"Latest run: {latest.run_id} · {latest.started_at} · {latest.status}")
    except SQLAlchemyError:
        _fail("Could not read crawl status. Check that migrations have been applied.")
    finally:
        engine.dispose()


@sources_app.command("list")
def sources_list(
    config_dir: Annotated[Path, typer.Option(help="Configuration directory.")] = Path("config"),
) -> None:
    """List sources from sources.yml without exposing credentials."""
    try:
        _, sources, _ = validate_config(config_dir)
    except CrawlerError as exc:
        _fail(str(exc))
    table = Table("ID", "Name", "Platform", "Collector", "Enabled", "Poll seconds")
    for source in sources.sources:
        table.add_row(
            source.id,
            source.name,
            source.platform,
            source.collector_type,
            str(source.enabled),
            str(source.poll_interval_seconds),
        )
    console.print(table)
    if not sources.sources:
        console.print("No monitoring sources are configured.")


@sources_app.command("validate")
def sources_validate(
    config_dir: Annotated[Path, typer.Option(help="Configuration directory.")] = Path("config"),
) -> None:
    """Validate every source URL, collector type, and configured polling limit."""
    try:
        _, sources, _ = validate_config(config_dir)
    except CrawlerError as exc:
        _fail(str(exc))
    enabled = sum(source.enabled for source in sources.sources)
    console.print(
        f"[green]Valid[/green] · configured={len(sources.sources)} · enabled={enabled} · "
        "all source URLs use public HTTP(S) without embedded credentials"
    )


@sources_app.command("health")
def sources_health() -> None:
    """Show durable last-success and last-failure status for every stored source."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            sources = list(
                session.scalars(select(Source).order_by(Source.platform, Source.id)).all()
            )
            crawls = list(session.scalars(select(Crawl).order_by(Crawl.started_at.desc())).all())
        by_source: dict[str, list[Crawl]] = {}
        for crawl in crawls:
            if crawl.source_id is not None:
                by_source.setdefault(crawl.source_id, []).append(crawl)
        table = Table(
            "Source", "Platform", "State", "Last success UTC", "Last failure UTC", "Latest status"
        )
        for source in sources:
            history = by_source.get(source.id, [])
            success = next((row for row in history if row.status in {"SUCCEEDED", "CHANGED"}), None)
            failure = next((row for row in history if row.status.startswith("FAILED")), None)
            latest = history[0] if history else None
            state = (
                "UNVERIFIED"
                if latest is None
                else "DEGRADED"
                if latest.status.startswith("FAILED")
                else "HEALTHY"
                if latest.status in {"SUCCEEDED", "CHANGED"}
                else latest.status
            )
            table.add_row(
                source.id,
                source.platform,
                state,
                str(success.completed_at or success.started_at) if success else "—",
                str(failure.completed_at or failure.started_at) if failure else "—",
                latest.status if latest else "NO HISTORY",
            )
        console.print(table)
        if not sources:
            console.print("No monitoring sources are stored.")
    except SQLAlchemyError:
        _fail("Could not read source health history. Check database migrations.")
    finally:
        engine.dispose()


@releases_app.command("list")
def releases_list(limit: Limit = 50) -> None:
    """List stored release and official artifact metadata."""
    _show_rows(
        Release,
        limit,
        (
            ("Version", "version"),
            ("Platform", "platform"),
            ("Released", "released_at"),
            ("Artifact SHA-256", "artifact_sha256"),
            ("Bytes", "artifact_size"),
        ),
        order_by="released_at",
    )


@releases_app.command("compare")
def releases_compare(
    version_a: str,
    version_b: str,
    platform: Literal["android", "ios"] = "android",
) -> None:
    """Compare persisted release metadata and observed events between two versions."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            first = session.scalar(
                select(Release).where(Release.platform == platform, Release.version == version_a)
            )
            second = session.scalar(
                select(Release).where(Release.platform == platform, Release.version == version_b)
            )
            if first is None or second is None:
                _fail("One or both versions were not found in stored release history.")
            lower, upper = sorted(
                (first.released_at or first.created_at, second.released_at or second.created_at)
            )
            events = list(
                session.scalars(
                    select(ChangeEventRecord)
                    .where(
                        ChangeEventRecord.platform == first.platform,
                        ChangeEventRecord.detected_at >= lower,
                        ChangeEventRecord.detected_at <= upper,
                    )
                    .order_by(ChangeEventRecord.detected_at)
                ).all()
            )
        table = Table("Field", version_a, version_b)
        for label, field in (
            ("Version", "version"),
            ("Released", "released_at"),
            ("Release URL", "source_url"),
            ("Artifact URL", "artifact_url"),
            ("Artifact SHA-256", "artifact_sha256"),
            ("Artifact bytes", "artifact_size"),
            ("Version code", "version_code"),
        ):
            table.add_row(
                label,
                str(getattr(first, field) or "unknown"),
                str(getattr(second, field) or "unknown"),
            )
        console.print(table)
        console.print(f"Observed source events in range: {len(events)}")
        for event in events:
            console.print(
                f"• {event.detected_at} · {event.source_id} · {event.category} · {event.id}"
            )
        if not events:
            console.print("No persisted change events fall in this release interval.")
    except SQLAlchemyError:
        _fail("Could not compare releases. Check that migrations have been applied.")
    finally:
        engine.dispose()


@snapshots_app.command("list")
def snapshots_list(limit: Limit = 50) -> None:
    """List the most recent snapshot metadata records."""
    _show_rows(
        Snapshot,
        limit,
        (
            ("ID", "id"),
            ("Source", "source_id"),
            ("SHA-256", "sha256"),
            ("Bytes", "content_length"),
            ("Captured UTC", "captured_at"),
        ),
        order_by="captured_at",
    )


@events_app.command("list")
def events_list(limit: Limit = 50) -> None:
    """List the most recent change events and their lifecycle status."""
    _show_rows(
        ChangeEventRecord,
        limit,
        (
            ("ID", "id"),
            ("Source", "source_id"),
            ("Category", "category"),
            ("Status", "status"),
            ("Detected UTC", "detected_at"),
        ),
        order_by="detected_at",
    )


@dna_app.command("list")
def dna_list(
    platform: Literal["android", "ios"] = "android",
    limit: Limit = 50,
) -> None:
    """List release metadata and whether a stored DNA profile exists."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            rows = session.execute(
                select(Release, ReleaseDNAProfile.id)
                .outerjoin(ReleaseDNAProfile, ReleaseDNAProfile.release_id == Release.id)
                .where(Release.platform == platform)
                .order_by(Release.released_at.desc(), Release.created_at.desc())
                .limit(limit)
            ).all()
        table = Table("Platform", "Version", "Released", "DNA", "Source URL")
        for release, profile_id in rows:
            table.add_row(
                release.platform,
                release.version,
                str(release.released_at or "unknown"),
                "generated" if profile_id else "not generated",
                release.source_url or "unknown",
            )
        console.print(table)
        if not rows:
            console.print(f"No {platform} releases are stored.")
    except SQLAlchemyError:
        _fail("Could not list Release DNA. Apply database migrations first.")
    finally:
        engine.dispose()


@dna_app.command("generate")
def dna_generate(version: str, platform: Literal["android", "ios"] = "android") -> None:
    """Generate a historical technical profile from stored release metadata."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            profile, created = generate_release_dna(session, platform=platform, version=version)
            session.commit()
        console.print(
            f"Release DNA {'stored' if created else 'already current'} · "
            f"platform={platform} · version={version} · profile={profile.id} · "
            f"confidence={profile.confidence}"
        )
        console.print_json(json.dumps(profile.profile_json, ensure_ascii=False))
    except CrawlerError as exc:
        _fail(str(exc))
    except SQLAlchemyError:
        _fail("Could not generate Release DNA. Apply database migrations first.")
    finally:
        engine.dispose()


@dna_app.command("compare")
def dna_compare(
    version_a: str,
    version_b: str,
    platform: Literal["android", "ios"] = "android",
) -> None:
    """Compare two generated profiles using their persisted fields."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            comparison = compare_release_dna(
                session, platform=platform, version_a=version_a, version_b=version_b
            )
        console.print_json(json.dumps(comparison, ensure_ascii=False))
    except CrawlerError as exc:
        _fail(str(exc))
    except SQLAlchemyError:
        _fail("Could not compare Release DNA. Apply database migrations first.")
    finally:
        engine.dispose()


@features_app.command("record")
def features_record(
    feature_name: str,
    version: str,
    platform: Literal["android", "ios"] = "android",
    state: str = "UNKNOWN",
    evidence_refs: Annotated[
        list[str] | None, typer.Option("--evidence-ref", help="HTTPS URL or stored evidence:<id>.")
    ] = None,
    confidence: str = "POSSIBLE",
    detection_method: str = "HUMAN_REVIEW",
    description: str = "",
) -> None:
    """Append an evidence-linked lifecycle observation to a stored release."""
    evidence_refs = evidence_refs or []
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            row, created = record_feature_observation(
                session,
                feature_name=feature_name,
                platform=platform,
                version=version,
                lifecycle_state=state,
                evidence_refs=evidence_refs,
                confidence=confidence,
                detection_method=detection_method,
                description=description,
            )
            session.commit()
        console.print(
            f"Feature observation {'stored' if created else 'already stored'} · "
            f"{row.feature_name} · {row.platform} {version} · {row.lifecycle_state} · "
            f"confidence={row.confidence} · evidence={len(row.evidence_refs)}"
        )
    except CrawlerError as exc:
        _fail(str(exc))
    except SQLAlchemyError:
        _fail("Could not record the feature observation. Apply database migrations first.")
    finally:
        engine.dispose()


@features_app.command("list")
def features_list(
    platform: Literal["android", "ios", "all"] = "all",
    limit: Limit = 50,
) -> None:
    """List stored feature lifecycle observations."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            query = select(FeatureObservation).order_by(
                FeatureObservation.observed_at.desc(), FeatureObservation.id
            )
            if platform != "all":
                query = query.where(FeatureObservation.platform == platform)
            rows = list(session.scalars(query.limit(limit)).all())
        table = Table("Feature", "Platform", "State", "Confidence", "Release", "Evidence")
        for row in rows:
            table.add_row(
                row.feature_name,
                row.platform,
                row.lifecycle_state,
                row.confidence,
                row.release_id,
                str(len(row.evidence_refs)),
            )
        console.print(table)
        if not rows:
            console.print("No feature observations are stored.")
    except SQLAlchemyError:
        _fail("Could not list feature history. Apply database migrations first.")
    finally:
        engine.dispose()


@features_app.command("history")
def features_history(feature_name: str) -> None:
    """Show observations for a feature name or stable feature key."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            rows = feature_history(session, feature_name)
        table = Table("Platform", "Release", "State", "Confidence", "Method", "Evidence")
        for row in rows:
            table.add_row(
                row.platform,
                row.release_id,
                row.lifecycle_state,
                row.confidence,
                row.detection_method,
                ", ".join(row.evidence_refs),
            )
        console.print(table)
        if not rows:
            console.print("No observations exist for that feature.")
    except SQLAlchemyError:
        _fail("Could not read feature history. Apply database migrations first.")
    finally:
        engine.dispose()


@security_app.command("record")
def security_record(
    platform: Literal["android", "ios"],
    category: str,
    explanation: str,
    recommendation: str,
    evidence_refs: Annotated[
        list[str] | None, typer.Option("--evidence-ref", help="HTTPS URL or stored evidence:<id>.")
    ] = None,
    severity: str = "INFORMATIONAL",
    status: str = "POTENTIAL_CONCERN",
    confidence: str = "POSSIBLE",
    version: str | None = None,
    affected_component: str | None = None,
    advisory_id: str | None = None,
    advisory_url: str | None = None,
) -> None:
    """Store a finding with evidence, confidence, and a defensive recommendation."""
    evidence_refs = evidence_refs or []
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            row, created = record_security_finding(
                session,
                platform=platform,
                category=category,
                severity=severity,
                status=status,
                confidence=confidence,
                explanation=explanation,
                recommendation=recommendation,
                evidence_refs=evidence_refs,
                version=version,
                affected_component=affected_component,
                advisory_id=advisory_id,
                advisory_url=advisory_url,
            )
            session.commit()
            dispatcher = _internal_notification_dispatcher()
            if dispatcher is not None:
                dispatcher.security_finding(session, row)
        console.print(
            f"Security finding {'stored' if created else 'already stored'} · "
            f"{row.platform} · {row.severity} · status={row.status} · "
            f"evidence={len(row.evidence_refs)}"
        )
    except CrawlerError as exc:
        _fail(str(exc))
    except SQLAlchemyError:
        _fail("Could not record the security finding. Apply database migrations first.")
    finally:
        engine.dispose()


@security_app.command("findings")
def security_findings(severity: str | None = None) -> None:
    """List stored findings, optionally filtered by severity."""
    _show_security_findings(severity=severity, advisories_only=False)


@security_app.command("advisories")
def security_advisories() -> None:
    """List stored security findings linked to an advisory identifier."""
    _show_security_findings(severity=None, advisories_only=True)


@security_app.command("osv-sync")
def security_osv_sync(version: str) -> None:
    """Inventory the official Android wallet Cargo.lock and check exact versions in OSV."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            result = asyncio.run(sync_android_cargo_lockfile(session, version=version))
            session.commit()
            release_id = session.scalar(
                select(Release.id).where(
                    Release.platform == "android", Release.version == result.version
                )
            )
            findings = (
                list(
                    session.scalars(
                        select(SecurityFinding)
                        .where(
                            SecurityFinding.release_id == release_id,
                            SecurityFinding.category == "DEPENDENCY_ADVISORY",
                        )
                        .order_by(SecurityFinding.created_at, SecurityFinding.id)
                    ).all()
                )
                if release_id is not None
                else []
            )
            dispatcher = _internal_notification_dispatcher()
            if dispatcher is not None:
                for finding in findings:
                    dispatcher.security_finding(session, finding)
        console.print(
            f"OSV exact-version check complete · Android {result.version} · "
            f"crates.io packages={result.packages_seen} · "
            f"inventory added={result.inventory_created} · "
            f"advisories matched={result.advisories_matched} · "
            f"new potential findings={result.findings_created}"
        )
        console.print(
            "Coverage: official gram-wallet Cargo.lock only; OSV matches are potential exposure, "
            "not reachability or exploitability confirmation."
        )
    except CrawlerError as exc:
        _fail(str(exc))
    except Exception as exc:
        _fail(f"OSV dependency check could not complete ({type(exc).__name__}).")
    finally:
        engine.dispose()


def _show_security_findings(*, severity: str | None, advisories_only: bool) -> None:
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            rows = list_security_findings(
                session, severity=severity, advisories_only=advisories_only
            )
        table = Table("Platform", "Severity", "Status", "Category", "Advisory", "Component")
        for row in rows:
            table.add_row(
                row.platform,
                row.severity,
                row.status,
                row.category,
                row.advisory_id or "—",
                row.affected_component or "—",
            )
        console.print(table)
        if not rows:
            console.print("No matching security findings are stored.")
    except SQLAlchemyError:
        _fail("Could not read security findings. Apply database migrations first.")
    finally:
        engine.dispose()


@parity_app.command("compare")
def parity_compare() -> None:
    """Compare latest recorded feature observations and persist changed snapshots."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            created = compare_feature_parity(session)
            session.commit()
        if not created:
            console.print("No new parity snapshots; current observations are unchanged.")
            return
        table = Table("Feature key", "Classification", "Android", "iOS", "Confidence")
        for row in created:
            table.add_row(
                row.feature_key,
                row.classification,
                row.android_state,
                row.ios_state,
                row.confidence,
            )
        console.print(table)
    except SQLAlchemyError:
        _fail("Could not compare platform parity. Apply database migrations first.")
    finally:
        engine.dispose()


@parity_app.command("overview")
def parity_overview(limit: Limit = 50) -> None:
    """List persisted cross-platform parity snapshots."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            rows = list(
                session.scalars(
                    select(ParitySnapshot).order_by(ParitySnapshot.compared_at.desc()).limit(limit)
                ).all()
            )
        table = Table("Feature key", "Classification", "Android", "iOS", "Confidence")
        for row in rows:
            table.add_row(
                row.feature_key,
                row.classification,
                row.android_state,
                row.ios_state,
                row.confidence,
            )
        console.print(table)
        if not rows:
            console.print("No parity snapshots are stored.")
    except SQLAlchemyError:
        _fail("Could not read parity history. Apply database migrations first.")
    finally:
        engine.dispose()


@search_app.command("ask")
def search_ask(
    question: str,
    limit: Annotated[int, typer.Option(min=1, max=200)] = 50,
    ai_synthesis: Annotated[
        bool, typer.Option("--ai", help="Add optional AI synthesis with validated evidence IDs.")
    ] = False,
    config_dir: Annotated[Path, typer.Option(help="AI provider configuration directory.")] = Path(
        "config"
    ),
) -> None:
    """Search persisted evidence; optional AI output is constrained to retrieved citations."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            result = search_intelligence(session, question, limit=limit)
            session.commit()
            query_id = result.id
            if ai_synthesis and result.evidence_sufficient:
                try:
                    provider, options = _ai_provider(config_dir)
                    result = asyncio.run(synthesize_search_query(result, provider, options=options))
                    session.commit()
                except Exception as exc:
                    session.rollback()
                    fallback = session.get(IntelligenceQuery, query_id)
                    console.print(
                        f"[yellow]AI synthesis unavailable ({type(exc).__name__}); "
                        "deterministic evidence results are retained.[/yellow]"
                    )
                    if fallback is not None:
                        result = fallback
            elif ai_synthesis:
                console.print("[yellow]No matching evidence; AI synthesis was skipped.[/yellow]")
        console.print(result.answer, markup=False)
        console.print_json(json.dumps(result.answer_json, ensure_ascii=False))
        console.print(f"Query stored · id={result.id} · evidence={len(result.evidence_refs)}")
    except CrawlerError as exc:
        _fail(str(exc))
    except SQLAlchemyError:
        _fail("Could not search stored intelligence. Apply database migrations first.")
    finally:
        engine.dispose()


@ai_app.command("analyze")
def ai_analyze(
    event_id: str,
    config_dir: Annotated[Path, typer.Option(help="Configuration directory.")] = Path("config"),
) -> None:
    """Investigate one persisted change event through the configured AI provider."""
    provider, options = _ai_provider(config_dir)
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            analysis, row = asyncio.run(
                analyze_and_store(session, event_id, provider, options=options)
            )
            dispatcher = _internal_notification_dispatcher()
            event = session.get(ChangeEventRecord, event_id)
            if dispatcher is not None and event is not None:
                claim_lines = [
                    f"• {claim.statement} [{claim.confidence.value}]\n"
                    f"  Evidence: {', '.join(claim.evidence_ids) or 'none'}"
                    for claim in analysis.claims
                ]
                evidence_refs = tuple(
                    dict.fromkeys(
                        reference
                        for claim in analysis.claims
                        for reference in claim.evidence_ids
                    )
                )[:20]
                dispatcher.send(
                    session,
                    channel=Channel.INTELLIGENCE,
                    title="AI investigation completed",
                    body=(
                        f"Event: {event.category} · {event.platform}\n"
                        f"Summary: {analysis.summary}\n"
                        + "\n".join(claim_lines or ["No evidence-backed claims were returned."])
                    ),
                    notification_key="ai_analysis_completed",
                    event_id=event.id,
                    source_url=event.current_artifact_ref,
                    evidence_refs=evidence_refs,
                    status="SUCCEEDED",
                    occurred_at=row.created_at,
                )
        console.print(
            f"Analysis [green]stored[/green] · id={row.id} · provider={row.provider} · "
            f"model={row.model} · claims={len(analysis.claims)} · evidence={len(analysis.evidence)}"
        )
        for claim in analysis.claims:
            console.print(
                f"• {claim.effective_confidence.value} · "
                f"{', '.join(item.value for item in claim.classifications) or 'UNCLASSIFIED'} · "
                f"{claim.statement} · evidence={','.join(claim.evidence_ids)}"
            )
    except Exception as exc:
        _fail(
            f"AI investigation failed ({type(exc).__name__}). "
            "Check provider configuration and event ID."
        )
    finally:
        engine.dispose()


@ai_app.command("usage")
def ai_usage() -> None:
    """Show persisted provider usage and reported costs without exposing credentials."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            rows = session.execute(
                select(
                    AIAnalysis.provider,
                    AIAnalysis.model,
                    func.count(),
                    func.coalesce(func.sum(AIAnalysis.prompt_tokens), 0),
                    func.coalesce(func.sum(AIAnalysis.completion_tokens), 0),
                    func.coalesce(func.sum(AIAnalysis.cost_usd), 0),
                )
                .where(AIAnalysis.status == "SUCCEEDED")
                .group_by(AIAnalysis.provider, AIAnalysis.model)
                .order_by(AIAnalysis.provider, AIAnalysis.model)
            ).all()
        if not rows:
            console.print("No successful AI analyses have recorded usage yet.")
            return
        table = Table(
            "Provider", "Model", "Analyses", "Prompt tokens", "Completion tokens", "Reported USD"
        )
        for provider_name, model, count, prompt, completion, cost in rows:
            table.add_row(
                str(provider_name), str(model), str(count), str(prompt), str(completion), str(cost)
            )
        console.print(table)
        console.print(
            "Costs are provider-reported when available; missing cost data is recorded as zero."
        )
    except SQLAlchemyError:
        _fail("Could not read AI usage. Check that database migrations have been applied.")
    finally:
        engine.dispose()


@scheduler_app.command("run-once")
def scheduler_run_once(
    force: Annotated[
        bool, typer.Option(help="Ignore configured source polling intervals.")
    ] = False,
    max_jobs: Annotated[int, typer.Option(min=1, max=100)] = 10,
    config_dir: Annotated[Path, typer.Option(help="Configuration directory.")] = Path("config"),
) -> None:
    """Run one source-monitoring and release-intelligence cycle."""
    from nicegram_crawler.orchestration import AutomaticReleasePipeline

    try:
        configure_logging(load_runtime_settings(config_dir).log_level)
        result = asyncio.run(
            AutomaticReleasePipeline(config_dir).run_once(force=force, max_jobs=max_jobs)
        )
    except Exception as exc:
        _fail(
            f"Automatic pipeline failed ({type(exc).__name__}). "
            "Check configuration and migration status."
        )
    console.print(
        f"Run [bold]{result.run_id}[/bold] · status={result.status} · "
        f"queued={result.queued_jobs} · processed={result.processed_jobs} · "
        f"reports={result.reports_created}"
    )
    if result.error:
        console.print(f"[yellow]{result.error}[/yellow]")


@scheduler_app.command("run")
def scheduler_run(
    interval_seconds: Annotated[int, typer.Option(min=60, max=604800)] = 3600,
    max_jobs: Annotated[int, typer.Option(min=1, max=100)] = 10,
    force: Annotated[
        bool, typer.Option(help="Ignore configured source polling intervals.")
    ] = False,
    config_dir: Annotated[Path, typer.Option(help="Configuration directory.")] = Path("config"),
) -> None:
    """Run a restart-safe scheduler until interrupted with Ctrl-C or SIGTERM."""
    from nicegram_crawler.orchestration import AutomaticReleasePipeline

    try:
        configure_logging(load_runtime_settings(config_dir).log_level)
    except Exception as exc:
        _fail(f"Could not configure scheduler logging ({type(exc).__name__}).")
    try:

        async def serve() -> None:
            stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            for received_signal in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(received_signal, stop.set)
                except NotImplementedError:
                    pass
            await AutomaticReleasePipeline(config_dir).run_forever(
                interval_seconds=interval_seconds,
                max_jobs=max_jobs,
                force=force,
                stop_event=stop,
            )

        asyncio.run(serve())
    except KeyboardInterrupt:
        console.print("Scheduler stopped.")
    except Exception as exc:
        _fail(f"Automatic scheduler stopped ({type(exc).__name__}).")


@scheduler_app.command("status")
def scheduler_status() -> None:
    """Show durable pipeline run, job, and AI usage status."""
    from nicegram_crawler.orchestration import pipeline_status

    try:
        settings = load_runtime_settings()
        status = pipeline_status(settings.database_url)
    except Exception as exc:
        _fail(f"Could not read pipeline status ({type(exc).__name__}). Check migrations.")
    latest = status["latest"]
    if latest is None:
        console.print("No automatic pipeline runs are recorded.")
    else:
        console.print(
            f"Latest run: {latest.id} · {latest.status} · started={latest.started_at} · "
            f"completed={latest.completed_at or 'in progress'}"
        )
        if latest.error_summary:
            console.print(f"Latest safe error: {latest.error_summary}")
    table = Table("Job status", "Count")
    for job_status, count in sorted(status["job_counts"].items()):
        table.add_row(job_status, str(count))
    console.print(table)
    console.print(
        f"AI usage · prompt tokens={status['prompt_tokens']} · "
        f"completion tokens={status['completion_tokens']} · reported USD={status['cost_usd']}"
    )


@scheduler_app.command("retry-failed")
def scheduler_retry_failed() -> None:
    """Requeue jobs that exhausted their automatic retry budget."""
    from nicegram_crawler.orchestration import retry_failed_jobs

    try:
        count = retry_failed_jobs(load_runtime_settings().database_url)
    except Exception as exc:
        _fail(f"Could not retry failed pipeline jobs ({type(exc).__name__}). Check migrations.")
    console.print(f"Requeued {count} failed job(s).")


@ai_app.command("changelog")
def ai_changelog(
    version: str,
    platform: Literal["android", "ios"] = "android",
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the complete report as JSON.")
    ] = False,
    view: Annotated[
        Literal["user-friendly", "technical", "security", "developer"],
        typer.Option(help="Markdown report view to print or write."),
    ] = "user-friendly",
    output: Annotated[
        Path | None, typer.Option(help="Optional Markdown or JSON output path.")
    ] = None,
) -> None:
    """Generate and persist a release report from stored, evidence-linked AI analyses."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            current = session.scalar(
                select(Release).where(
                    Release.platform == platform,
                    Release.version == version,
                )
            )
            if current is None:
                _fail(
                    f"Release {version!r} was not found. "
                    "Run a crawl that includes this release first."
                )
            current_at = current.released_at or current.created_at
            previous = session.scalar(
                select(Release)
                .where(Release.platform == current.platform, Release.released_at < current_at)
                .order_by(Release.released_at.desc())
                .limit(1)
            )
            lower_at = previous.released_at if previous else None
            event_query = select(ChangeEventRecord.id).where(
                ChangeEventRecord.platform == current.platform,
                ChangeEventRecord.detected_at <= current_at,
            )
            if lower_at:
                event_query = event_query.where(ChangeEventRecord.detected_at > lower_at)
            event_ids = list(session.scalars(event_query).all())
            analyses = (
                list(
                    session.scalars(
                        select(AIAnalysis).where(AIAnalysis.event_id.in_(event_ids))
                    ).all()
                )
                if event_ids
                else []
            )
            claims = []
            evidence_by_id: dict[str, EvidenceItem] = {}
            for item in analyses:
                if not isinstance(item.output_json, dict):
                    continue
                parsed = validate_analysis(item.output_json)
                claims.extend(parsed.claims)
                evidence_by_id.update({record.id: record for record in parsed.evidence})
            analysis = AnalysisResponse(
                summary=f"Stored analyses associated with {len(event_ids)} observed event(s).",
                claims=claims,
                evidence=list(evidence_by_id.values()),
            )
            artifacts = generate_changelog(
                previous.version if previous else "previous evidence unavailable",
                current.version,
                analysis,
                platform=current.platform,
                previous_url=previous.source_url if previous else None,
                current_url=current.source_url,
            )
            report = persist_changelog(
                session, current.id, previous.id if previous else None, artifacts
            )
            session.commit()
            dispatcher = _internal_notification_dispatcher()
            if dispatcher is not None:
                claims_data = artifacts.report_json.get("claims", [])
                claim_lines: list[str] = []
                evidence_refs: list[str] = []
                if isinstance(claims_data, list):
                    for claim in claims_data:
                        if not isinstance(claim, dict):
                            continue
                        statement = claim.get("statement")
                        refs = claim.get("evidence_ids", [])
                        if not isinstance(statement, str):
                            continue
                        safe_refs = (
                            [reference for reference in refs if isinstance(reference, str)]
                            if isinstance(refs, list)
                            else []
                        )
                        evidence_refs.extend(safe_refs)
                        claim_lines.append(
                            f"• {statement}\n  Evidence: {', '.join(safe_refs) or 'none'}"
                        )
                generated_body = (
                    f"Platform: {current.platform}\n"
                    f"Version: {current.version}\n"
                    f"Report status: {report.workflow_status}\n"
                    "Evidence-backed summary: "
                    f"{artifacts.report_json.get('summary', 'No summary available.')}"
                )
                warnings = tuple(
                    item
                    for item in artifacts.report_json.get("limitations", [])
                    if isinstance(item, str)
                )
                if not bool(artifacts.report_json["evidence_sufficient"]):
                    warnings += (
                        "Evidence is insufficient; approval and public publishing are blocked.",
                    )
                dispatcher.send(
                    session,
                    channel=Channel.SYSTEM_LOGS,
                    title="Release report generated",
                    body=generated_body,
                    notification_key="release_report_generated",
                    report_id=report.id,
                    source_url=current.source_url,
                    status=report.workflow_status,
                    warnings=warnings,
                    occurred_at=report.created_at,
                )
                dispatcher.send(
                    session,
                    channel=Channel.REVIEW_DESK,
                    title=f"New release report generated · {current.version}",
                    body=(
                        f"{generated_body}\n\n"
                        f"Evidence summary:\n"
                        f"{artifacts.report_json.get('summary', 'No summary available.')}\n"
                        "Findings:\n"
                        + "\n".join(claim_lines or ["• No evidence-backed findings yet."])
                    ),
                    notification_key="report_generated",
                    report_id=report.id,
                    source_url=current.source_url,
                    evidence_refs=tuple(dict.fromkeys(evidence_refs))[:20],
                    status=report.workflow_status,
                    warnings=warnings,
                    occurred_at=report.created_at,
                )
            report_id = report.id
            enough = bool(artifacts.report_json["evidence_sufficient"])
            markdown = {
                "user-friendly": artifacts.user_friendly_markdown,
                "technical": artifacts.technical_markdown,
                "security": artifacts.security_markdown,
                "developer": artifacts.developer_markdown,
            }[view]
            report_json = artifacts.report_json
        if not enough:
            console.print(
                f"[yellow]Insufficient evidence[/yellow] · report attempt stored as {report_id}; "
                "no release changelog is ready to approve or publish."
            )
            console.print(
                "For internal review, submit with "
                f"`nicegram-crawler reports submit-review {report_id}`."
            )
            return
        if output:
            output.parent.mkdir(parents=True, exist_ok=True)
            content = json.dumps(report_json, indent=2, ensure_ascii=False) if as_json else markdown
            output.write_text(
                content + ("\n" if not content.endswith("\n") else ""), encoding="utf-8"
            )
            console.print(f"Wrote {output}")
        elif as_json:
            console.print_json(json.dumps(report_json, ensure_ascii=False))
        else:
            console.print(markdown, markup=False)
        console.print(
            f"Report stored · id={report_id} · evidence={len(evidence_by_id)} · "
            "workflow=AI_ANALYZED"
        )
        console.print(
            f"Submit for human review with `nicegram-crawler reports submit-review {report_id}`."
        )
    except SQLAlchemyError:
        _fail("Changelog generation failed while reading or storing report history.")
    finally:
        engine.dispose()


@telegram_app.command("test")
def telegram_test() -> None:
    """Check bot credentials with Telegram getMe; this does not send a message."""
    settings = load_runtime_settings()
    if not settings.telegram_bot_token:
        console.print("Telegram bot is not configured; set TELEGRAM_BOT_TOKEN in the environment.")
        return
    try:
        bot = TelegramPublisher(settings.telegram_bot_token)
        info = bot.get_me()
    except CrawlerError as exc:
        _fail(str(exc))
    username = info.get("username")
    console.print(
        f"Telegram Bot API reachable · bot=@{username if username else 'unnamed'} · no message sent"
    )


@telegram_app.command("channels")
def telegram_channels() -> None:
    """Show configured channel names and status without printing destination values."""
    configured = ChannelRouter(load_runtime_settings()).configured()
    table = Table("Channel", "Purpose", "Configured")
    purposes = {
        Channel.CHANGELOG: "Nicegram Crawler approved release notes",
        Channel.SYSTEM_LOGS: "Execution and infrastructure events",
        Channel.WATCHTOWER: "Source and release alerts",
        Channel.INTELLIGENCE: "Technical investigations",
        Channel.REVIEW_DESK: "Human report review",
    }
    for channel, is_configured in configured.items():
        table.add_row(channel.value, purposes[channel], "yes" if is_configured else "no")
    console.print(table)


@telegram_app.command("test-channel")
def telegram_test_channel(channel_name: str) -> None:
    """Check bot access to one configured destination with getChat; send no message."""
    channel = _channel_from_name(channel_name)
    settings = load_runtime_settings()
    if not settings.telegram_bot_token:
        _fail("Set TELEGRAM_BOT_TOKEN before checking a Telegram destination.")
    try:
        route = ChannelRouter(settings).resolve(channel)
        bot = TelegramPublisher(settings.telegram_bot_token)
        result = bot.get_chat(route.target)
        bot_identity = bot.get_me().get("id")
        if not isinstance(bot_identity, int):
            _fail("Telegram did not return a bot identity for the permission check.")
        membership = bot.get_chat_member(route.target, bot_identity)
    except CrawlerError as exc:
        _fail(str(exc))
    destination_type = result.get("type")
    membership_status = membership.get("status")
    can_post = membership.get("can_post_messages")
    permission = "yes" if can_post is True else "no" if can_post is False else "not applicable"
    console.print(
        f"Telegram destination reachable · channel={channel.value} · "
        f"type={destination_type if isinstance(destination_type, str) else 'unknown'} · "
        f"bot membership={membership_status if isinstance(membership_status, str) else 'unknown'} "
        "· "
        f"can post={permission} · no message sent"
    )


@telegram_app.command("preview")
def telegram_preview(channel_name: str, title: str, body: str) -> None:
    """Preview one safely formatted channel message without contacting Telegram."""
    channel = _channel_from_name(channel_name)
    messages = format_channel_message(channel, title, body)
    for index, message in enumerate(messages, start=1):
        if len(messages) > 1:
            console.print(f"Part {index}/{len(messages)}")
        console.print(message, markup=False)


@telegram_app.command("publish-report")
def telegram_publish_report(
    report_id: str,
    confirm_live: Annotated[
        bool, typer.Option("--confirm-live", help="Allow a real send when mode is ENABLED.")
    ] = False,
) -> None:
    """Publish an approved report to the public changelog channel."""
    config = load_telegram_config()
    settings = load_runtime_settings()
    try:
        route = ChannelRouter(settings).resolve(Channel.CHANGELOG)
    except CrawlerError as exc:
        _fail(str(exc))
    live = config.mode == "ENABLED" and confirm_live
    if live and not settings.telegram_bot_token:
        _fail("Set TELEGRAM_BOT_TOKEN before a confirmed live publication.")
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            report = session.get(ChangelogReport, report_id)
            if report is None:
                _fail("Changelog report was not found.")
            if report.workflow_status not in {"APPROVED", "PUBLISHED"}:
                _fail("Only human-approved reports can be sent to the public channel.")
            if not report.report_json.get("evidence_sufficient"):
                _fail("This report has insufficient evidence and cannot be published.")
            release = session.get(Release, report.release_id)
            version = release.version if release else "Nicegram Android"
            source_url = release.source_url if release else None
            text_body = _markdown_to_plain(report.markdown_content)
            messages = format_channel_message(
                Channel.CHANGELOG,
                f"🚀 NICEGRAM ANDROID {version} · APPROVED RELEASE CHANGELOG",
                text_body,
                source_url=source_url,
                status="PUBLISHED" if report.workflow_status == "PUBLISHED" else "APPROVED",
            )
            token = settings.telegram_bot_token if live else None
            live_publisher = TelegramPublisher(token) if token else None
            service = PublicationService(
                retry_policy=RetryPolicy(
                    max_attempts=config.max_attempts,
                    max_delay_seconds=config.max_delay_seconds,
                ),
                live_publisher=live_publisher,
            )
            results = service.publish_parts(
                session,
                report_id=report_id,
                route_channel=Channel.CHANGELOG,
                target=route.target,
                messages=messages,
                dry_run=not live,
                confirmed=confirm_live,
            )
            if (
                live
                and report.workflow_status == "APPROVED"
                and all(result.status == "DELIVERED" for result in results)
            ):
                ReportWorkflowService().mark_published(session, report_id)
                session.commit()
        console.print(f"Telegram {route.channel.value} · parts={len(results)}")
        for result in results:
            console.print(
                f"{result.status} · delivery={result.delivery_id} · duplicate={result.duplicate} · "
                f"attempts={result.attempt_count} · "
                f"message_id={result.external_message_id or 'n/a'}"
            )
        if config.mode == "ENABLED" and not confirm_live:
            console.print(
                "Live mode is enabled; pass --confirm-live to send. This invocation was dry-run."
            )
        if not live:
            console.print("Dry-run does not mark the report as publicly published.")
    except Exception as exc:
        _fail(f"Telegram publication failed ({type(exc).__name__}).")
    finally:
        engine.dispose()


telegram_app.command("publish-approved-report")(telegram_publish_report)


@telegram_app.command("publish-event")
def telegram_publish_event(
    event_id: str,
    channel_name: Annotated[
        str,
        typer.Option(
            "--channel", help="Internal destination: watchtower, system_logs, or intelligence."
        ),
    ] = Channel.WATCHTOWER.value,
    confirm_live: Annotated[
        bool, typer.Option("--confirm-live", help="Allow a real send when mode is ENABLED.")
    ] = False,
) -> None:
    """Route a source event to one explicitly named internal channel."""
    config = load_telegram_config()
    settings = load_runtime_settings()
    channel = _channel_from_name(channel_name)
    if channel not in {Channel.SYSTEM_LOGS, Channel.WATCHTOWER, Channel.INTELLIGENCE}:
        _fail("Event notifications may use system_logs, watchtower, or intelligence only.")
    try:
        route = ChannelRouter(settings).resolve(channel)
    except CrawlerError as exc:
        _fail(str(exc))
    live = config.internal_mode == "ENABLED" and confirm_live
    if live and not settings.telegram_bot_token:
        _fail("Set TELEGRAM_BOT_TOKEN before a confirmed live publication.")
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            event = session.get(ChangeEventRecord, event_id)
            if event is None:
                _fail("Change event was not found.")
            source = session.get(Source, event.source_id)
            analyses = list(
                session.scalars(
                    select(AIAnalysis)
                    .where(AIAnalysis.event_id == event_id)
                    .order_by(AIAnalysis.created_at.desc())
                ).all()
            )
            claims: list[str] = []
            evidence_refs: list[str] = list(event.evidence_refs)
            if analyses and isinstance(analyses[0].output_json, dict):
                validated = validate_analysis(analyses[0].output_json)
                claims = [
                    f"• {claim.statement} "
                    f"[{claim.confidence.value.lower()}; "
                    f"{claim.verification_status.value.lower()}] "
                    f"[evidence: {', '.join(claim.evidence_ids)}]"
                    for claim in validated.claims
                    if claim.evidence_ids
                ]
                evidence_refs.extend(
                    evidence_id for claim in validated.claims for evidence_id in claim.evidence_ids
                )
            body = (
                "\n".join(claims)
                or "Observed source content changed; Crawl AI analysis is not available yet."
            )
            messages = format_channel_message(
                channel,
                "New changes of Nicegram",
                body,
                source_url=source.url if source else None,
                evidence_refs=tuple(dict.fromkeys(evidence_refs))[:12],
                status="INFO",
            )
            live_publisher = (
                TelegramPublisher(settings.telegram_bot_token)
                if live and settings.telegram_bot_token
                else None
            )
            results = PublicationService(
                retry_policy=RetryPolicy(
                    max_attempts=config.max_attempts, max_delay_seconds=config.max_delay_seconds
                ),
                live_publisher=live_publisher,
            ).publish_parts(
                session,
                event_id=event_id,
                route_channel=channel,
                target=route.target,
                messages=messages,
                dry_run=not live,
                confirmed=confirm_live,
            )
        console.print(f"Telegram {route.channel.value} · parts={len(results)}")
        for result in results:
            console.print(
                f"{result.status} · delivery={result.delivery_id} · duplicate={result.duplicate} · "
                f"attempts={result.attempt_count}"
            )
        if config.internal_mode == "ENABLED" and not confirm_live:
            console.print(
                "Internal live mode is enabled; pass --confirm-live to send. This was a dry-run."
            )
    except Exception as exc:
        _fail(f"Telegram publication failed ({type(exc).__name__}).")
    finally:
        engine.dispose()


@reports_app.command("submit-review")
def report_submit_review(
    report_id: str,
    submitted_by: Annotated[str, typer.Option("--submitted-by")] = "cli",
    confirm_live: Annotated[
        bool,
        typer.Option(
            "--confirm-live", help="Send only when telegram.yml internal_mode is ENABLED."
        ),
    ] = False,
) -> None:
    """Submit a generated report to Review Desk; default behavior is dry-run."""
    config = load_telegram_config()
    settings = load_runtime_settings()
    try:
        route = ChannelRouter(settings).resolve(Channel.REVIEW_DESK)
    except CrawlerError as exc:
        _fail(str(exc))
    live = config.internal_mode == "ENABLED" and confirm_live
    if live and not settings.telegram_bot_token:
        _fail("Set TELEGRAM_BOT_TOKEN before a confirmed live publication.")
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            report = session.get(ChangelogReport, report_id)
            if report is None:
                _fail("Changelog report was not found.")
            release = session.get(Release, report.release_id)
            previous = (
                session.get(Release, report.previous_release_id)
                if report.previous_release_id
                else None
            )
            version = release.version if release else "unknown release"
            previous_version = previous.version if previous else "previous release unavailable"
            claims_data = report.report_json.get("claims", [])
            claim_lines = []
            references: list[str] = []
            if isinstance(claims_data, list):
                for claim in claims_data:
                    if not isinstance(claim, dict):
                        continue
                    statement = claim.get("statement")
                    if not isinstance(statement, str):
                        continue
                    confidence = str(claim.get("confidence", "UNKNOWN"))
                    refs = claim.get("evidence_ids", [])
                    ref_text = ", ".join(str(item) for item in refs if isinstance(item, str))
                    references.extend(item for item in refs if isinstance(item, str))
                    claim_lines.append(
                        f"• {statement} [{confidence}]\n  Evidence: {ref_text or 'none'}"
                    )
            body_lines = [
                f"Comparison: {previous_version} → {version}",
                str(report.report_json.get("summary", "No summary available.")),
                "Findings:",
                *(claim_lines or ["• No evidence-backed findings are available."]),
            ]
            warnings: list[str] = []
            if not report.report_json.get("evidence_sufficient"):
                warnings.append(
                    "Evidence is insufficient; approval and public publishing are blocked."
                )
            unpublished = report.report_json.get("unpublished_claim_count", 0)
            if isinstance(unpublished, int) and unpublished > 0:
                warnings.append(
                    f"{unpublished} unsupported claim(s) were excluded from the report."
                )
            message = format_channel_message(
                Channel.REVIEW_DESK,
                f"Review requested · report {report.id}",
                "\n\n".join(body_lines),
                source_url=release.source_url if release else None,
                evidence_refs=tuple(dict.fromkeys(references))[:20],
                warnings=warnings,
                status="PENDING_REVIEW",
            )
            workflow = ReportWorkflowService()
            workflow.submit_for_review(session, report_id, actor=submitted_by)
            session.commit()
            live_publisher = (
                TelegramPublisher(settings.telegram_bot_token)
                if live and settings.telegram_bot_token
                else None
            )
            results = PublicationService(
                retry_policy=RetryPolicy(
                    max_attempts=config.max_attempts,
                    max_delay_seconds=config.max_delay_seconds,
                ),
                live_publisher=live_publisher,
            ).publish_parts(
                session,
                report_id=report_id,
                route_channel=Channel.REVIEW_DESK,
                target=route.target,
                messages=message,
                notification_key="report_submitted_for_review",
                dry_run=not live,
                confirmed=confirm_live,
            )
        console.print(
            f"Report {report_id} · PENDING_REVIEW · channel=review_desk · parts={len(results)}"
        )
        if not live:
            console.print(
                "Review Desk notification was recorded as a dry-run; no message was sent."
            )
    except Exception as exc:
        _fail(f"Review submission failed ({type(exc).__name__}).")
    finally:
        engine.dispose()


@reports_app.command("approve")
def report_approve(
    report_id: str,
    reviewer: Annotated[str, typer.Option("--reviewer", help="Human reviewer identity.")],
    reason: Annotated[str, typer.Option("--reason", help="Reason for approval.")],
) -> None:
    """Record a human approval; publication remains a separate command."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            report = ReportWorkflowService().approve(
                session, report_id, reviewer=reviewer, reason=reason
            )
            session.commit()
            _notify_review_decision(
                session,
                report,
                outcome="APPROVED",
                actor=reviewer,
                reason=reason,
            )
        console.print(f"Report {report_id} · status={report.workflow_status} · no message sent")
    except Exception as exc:
        _fail(f"Report approval failed ({type(exc).__name__}).")
    finally:
        engine.dispose()


@reports_app.command("reject")
def report_reject(
    report_id: str,
    reviewer: Annotated[str, typer.Option("--reviewer", help="Human reviewer identity.")],
    reason: Annotated[str, typer.Option("--reason", help="Reason for rejection.")],
) -> None:
    """Record a human rejection; rejected reports cannot be published publicly."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            report = ReportWorkflowService().reject(
                session, report_id, reviewer=reviewer, reason=reason
            )
            session.commit()
            _notify_review_decision(
                session,
                report,
                outcome="REJECTED",
                actor=reviewer,
                reason=reason,
            )
        console.print(f"Report {report_id} · status={report.workflow_status} · no message sent")
    except Exception as exc:
        _fail(f"Report rejection failed ({type(exc).__name__}).")
    finally:
        engine.dispose()


@reports_app.command("history")
def report_history(report_id: str) -> None:
    """Show the append-only report review and publication audit history."""
    engine = _engine()
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            report = session.get(ChangelogReport, report_id)
            if report is None:
                _fail("Changelog report was not found.")
            entries = ReportWorkflowService.history(session, report_id)
        table = Table("From", "To", "Actor", "Reason", "UTC")
        for entry in entries:
            table.add_row(
                entry.from_status,
                entry.to_status,
                entry.actor,
                (entry.note or "")[:160],
                str(entry.occurred_at),
            )
        console.print(table)
    except SQLAlchemyError:
        _fail("Could not read report workflow history.")
    finally:
        engine.dispose()


@apk_app.command("inspect")
def apk_inspect(
    path: Path,
    no_tools: Annotated[
        bool, typer.Option(help="Skip installed Android tool invocations.")
    ] = False,
) -> None:
    """Inspect an APK's hash, safe ZIP inventory, manifest, and available signing metadata."""
    try:
        result = inspect_apk(path, run_optional_tools=not no_tools)
    except CrawlerError as exc:
        _fail(str(exc))
    console.print_json(json.dumps(result.to_dict(), ensure_ascii=False))


@apk_app.command("download")
def apk_download(
    url: str,
    sha256: Annotated[
        str | None, typer.Option(help="Expected official GitHub asset digest.")
    ] = None,
    max_bytes: Annotated[int, typer.Option(min=1024, max=1_073_741_824)] = 268_435_456,
) -> None:
    """Download only an approved official GitHub release asset, verify and inspect it."""
    destination = Path("data/apk-temp")
    downloaded: Path | None = None
    try:
        downloaded = asyncio.run(
            download_official_apk(url, destination, max_bytes=max_bytes, expected_sha256=sha256)
        )
        result = inspect_apk(downloaded)
        console.print_json(json.dumps(result.to_dict(), ensure_ascii=False))
    except Exception as exc:
        _fail(f"APK download or inspection failed ({type(exc).__name__}).")
    finally:
        if downloaded is not None:
            cleanup_download(downloaded)


def _show_rows(
    model: type[Any],
    limit: int,
    columns: tuple[tuple[str, str], ...],
    *,
    order_by: str,
) -> None:
    engine = _engine()
    table = Table(*(heading for heading, _ in columns))
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            rows: list[Any] = list(
                session.scalars(
                    select(model).order_by(getattr(model, order_by).desc()).limit(limit)
                ).all()
            )
            for row in rows:
                table.add_row(*(str(getattr(row, attr) or "") for _, attr in columns))
        console.print(table)
        if not rows:
            console.print("No records found.")
    except SQLAlchemyError:
        _fail("Could not list records. Check that migrations have been applied.")
    finally:
        engine.dispose()


def _ai_provider(config_dir: Path) -> tuple[Any, RequestOptions]:
    try:
        _, _, ai = validate_config(config_dir)
        settings = load_runtime_settings(config_dir)
    except CrawlerError as exc:
        _fail(str(exc))
    provider_name = ai.provider
    model = ai.model
    if not provider_name or not model:
        _fail("Set provider and model in config/ai.yml before running Crawl AI.")
    normalized = provider_name.lower().replace("-", "_")
    api_keys = {
        "openai": settings.openai_api_key or settings.ai_provider_api_key,
        "anthropic": settings.anthropic_api_key or settings.ai_provider_api_key,
        "gemini": settings.gemini_api_key or settings.ai_provider_api_key,
        "openai_compatible": settings.ai_provider_api_key,
        "ollama": None,
    }
    api_key = api_keys.get(normalized)
    if normalized in {"openai", "anthropic", "gemini"} and not api_key:
        _fail(
            "Set the configured provider's API key in the environment; no credential was printed."
        )
    try:
        provider = create_provider(
            provider_name,
            model,
            api_key=api_key,
            base_url=str(ai.base_url) if ai.base_url else None,
        )
    except CrawlerError as exc:
        _fail(str(exc))
    return provider, RequestOptions(
        timeout_seconds=ai.request_timeout_seconds,
        max_retries=ai.max_retries,
    )


def _markdown_to_plain(markdown: str) -> str:
    """Remove common Markdown markers before HTML escaping by the shared formatter."""
    lines: list[str] = []
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            stripped = stripped.lstrip("#").strip()
        if stripped.startswith("- "):
            stripped = "• " + stripped[2:]
        stripped = stripped.replace("**", "").replace("`", "")
        if stripped:
            lines.append(stripped)
    return "\n".join(lines)


@app.command()
def health() -> None:
    """Check YAML configuration and database connectivity; does not run a crawl."""
    try:
        crawler, sources, _ = validate_config(Path("config"))
        telegram = load_telegram_config()
        engine = _engine()
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        engine.dispose()
    except CrawlerError as exc:
        _fail(str(exc))
    except SQLAlchemyError:
        _fail("Health check could not reach the database. Check database configuration.")
    console.print(
        "[green]Healthy[/green] · configuration valid · database reachable · "
        f"monitoring={'enabled' if crawler.monitoring.enabled else 'disabled'} · "
        f"enabled_sources={sum(source.enabled for source in sources.sources)} · "
        f"telegram={telegram.mode}"
    )


if __name__ == "__main__":
    app()
