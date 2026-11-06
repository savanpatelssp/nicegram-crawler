from pathlib import Path

import pytest

from nicegram_crawler.core.config import load_runtime_settings, validate_config
from nicegram_crawler.core.config.settings import RuntimeSettings, _validation_summary
from nicegram_crawler.core.exceptions import CrawlerError
from nicegram_crawler.notifications.routing import Channel, ChannelRouter


def test_project_configuration_validates() -> None:
    crawler, sources, ai = validate_config(Path("config"))
    assert crawler.monitoring.enabled is True
    assert {source.id for source in sources.sources} == {
        "nicegram-android-github",
        "nicegram-ios-github",
        "nicegram-ios-app-store",
        "nicegram-homepage",
        "nicegram-download-page",
        "nicegram-apk-announcements",
    }
    assert {source.platform for source in sources.sources} == {
        "android",
        "ios",
        "website",
        "telegram",
    }
    assert ai.provider == "openai_compatible"
    assert ai.model == "deepseek/deepseek-v4-flash-0731"
    assert str(ai.base_url) == "https://openrouter.ai/api/v1"


def test_invalid_configuration_has_file_context(tmp_path: Path) -> None:
    (tmp_path / "crawler.yml").write_text("project: []", encoding="utf-8")
    with pytest.raises(CrawlerError, match="crawler.yml"):
        validate_config(tmp_path)


def test_sources_require_a_valid_http_url(tmp_path: Path) -> None:
    (tmp_path / "crawler.yml").write_text(
        "project: {name: Crawler, owner: SP NET INC}\n"
        "storage: {snapshot_dir: data/snapshots, database_url: sqlite:///data/test.db}\n"
        "logging: {level: INFO, format: json}\n"
        "monitoring: {enabled: false, platform: android}\n",
        encoding="utf-8",
    )
    (tmp_path / "sources.yml").write_text(
        "sources: [{id: source, name: Source, platform: android, url: not-a-url}]\n",
        encoding="utf-8",
    )
    (tmp_path / "ai.yml").write_text(
        "provider: null\nmodel: null\nrequest_timeout_seconds: 30\nmax_retries: 2\n"
        "analysis: {require_evidence_for_confirmed_claims: true, "
        "allow_unverified_changelog_claims: false}\n",
        encoding="utf-8",
    )
    with pytest.raises(CrawlerError, match="sources.yml"):
        validate_config(tmp_path)


def test_environment_overrides_non_secret_yaml_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite:///data/override.db")
    settings = load_runtime_settings()
    assert settings.database_url == "sqlite:///data/override.db"


def test_all_telegram_channel_environment_settings_and_legacy_fallback() -> None:
    settings = RuntimeSettings(
        _env_file=None,
        telegram_channel_crawler_id="@crawler_channel",
        telegram_channel_system_logs_id="-1001001",
        telegram_channel_watchtower_id="@watch_tower",
        telegram_channel_intelligence_id="-1001002",
        telegram_channel_review_desk_id="@review_desk",
    )
    router = ChannelRouter(settings)
    assert router.resolve(Channel.CHANGELOG).target == "@crawler_channel"
    assert router.resolve(Channel.SYSTEM_LOGS).target == "-1001001"
    assert router.resolve(Channel.WATCHTOWER).target == "@watch_tower"
    assert router.resolve(Channel.INTELLIGENCE).target == "-1001002"
    assert router.resolve(Channel.REVIEW_DESK).target == "@review_desk"

    legacy_router = ChannelRouter(
        RuntimeSettings(_env_file=None, telegram_channel_changelog_id="@legacy_channel")
    )
    assert legacy_router.resolve(Channel.CHANGELOG).target == "@legacy_channel"


def test_telegram_channel_environment_variable_names_load(monkeypatch: pytest.MonkeyPatch) -> None:
    variables = {
        "TELEGRAM_CHANNEL_CRAWLER_ID": "@crawler_channel",
        "TELEGRAM_CHANNEL_SYSTEM_LOGS_ID": "-1002001",
        "TELEGRAM_CHANNEL_WATCHTOWER_ID": "@watch_tower",
        "TELEGRAM_CHANNEL_INTELLIGENCE_ID": "-1002002",
        "TELEGRAM_CHANNEL_REVIEW_DESK_ID": "@review_desk",
    }
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("TELEGRAM_CHANNEL_CHANGELOG_ID", raising=False)
    settings = RuntimeSettings(_env_file=None)
    routes = ChannelRouter(settings)
    assert routes.resolve(Channel.CHANGELOG).target == variables["TELEGRAM_CHANNEL_CRAWLER_ID"]
    assert (
        routes.resolve(Channel.SYSTEM_LOGS).target == variables["TELEGRAM_CHANNEL_SYSTEM_LOGS_ID"]
    )
    assert routes.resolve(Channel.WATCHTOWER).target == variables["TELEGRAM_CHANNEL_WATCHTOWER_ID"]
    assert (
        routes.resolve(Channel.INTELLIGENCE).target == variables["TELEGRAM_CHANNEL_INTELLIGENCE_ID"]
    )
    assert (
        routes.resolve(Channel.REVIEW_DESK).target == variables["TELEGRAM_CHANNEL_REVIEW_DESK_ID"]
    )


def test_legacy_changelog_environment_variable_is_a_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TELEGRAM_CHANNEL_CRAWLER_ID", raising=False)
    monkeypatch.setenv("TELEGRAM_CHANNEL_CHANGELOG_ID", "@legacy_changelog")
    settings = RuntimeSettings(_env_file=None)
    assert ChannelRouter(settings).resolve(Channel.CHANGELOG).target == "@legacy_changelog"


def test_new_crawler_environment_variable_takes_precedence_with_safe_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crawler_destination = "@new_crawler"
    legacy_destination = "@old_channel"
    monkeypatch.setenv("TELEGRAM_CHANNEL_CRAWLER_ID", crawler_destination)
    monkeypatch.setenv("TELEGRAM_CHANNEL_CHANGELOG_ID", legacy_destination)

    with pytest.warns(UserWarning, match="using TELEGRAM_CHANNEL_CRAWLER_ID") as captured:
        settings = RuntimeSettings(_env_file=None)

    warning = str(captured[0].message)
    assert crawler_destination not in warning
    assert legacy_destination not in warning
    assert ChannelRouter(settings).resolve(Channel.CHANGELOG).target == crawler_destination


def test_missing_public_destination_variables_report_unconfigured_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nicegram_crawler.core.exceptions import NotificationError

    monkeypatch.delenv("TELEGRAM_CHANNEL_CRAWLER_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_CHANNEL_CHANGELOG_ID", raising=False)
    router = ChannelRouter(RuntimeSettings(_env_file=None))

    assert router.configured()[Channel.CHANGELOG] is False
    with pytest.raises(NotificationError, match="TELEGRAM_CHANNEL_CRAWLER_ID") as error:
        router.resolve(Channel.CHANGELOG)
    assert "@" not in str(error.value)


def test_missing_telegram_channels_are_reported_without_destination_values() -> None:
    from nicegram_crawler.core.exceptions import NotificationError

    router = ChannelRouter(RuntimeSettings(_env_file=None))
    assert not any(router.configured().values())
    with pytest.raises(NotificationError, match="review_desk") as error:
        router.resolve(Channel.REVIEW_DESK)
    assert "-100" not in str(error.value)
    with pytest.raises(NotificationError, match="explicitly"):
        router.resolve_many(())


def test_telegram_destination_validation_does_not_echo_rejected_value() -> None:
    with pytest.raises(ValueError) as error:
        RuntimeSettings(_env_file=None, telegram_channel_review_desk_id="https://private.test")
    from pydantic import ValidationError

    assert isinstance(error.value, ValidationError)
    assert "private.test" not in _validation_summary(error.value)


def test_yaml_database_url_is_used_without_environment_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    (tmp_path / "crawler.yml").write_text(
        "project: {name: Crawler, owner: SP NET INC}\n"
        "storage: {snapshot_dir: data/snapshots, database_url: sqlite:///custom/path.db}\n"
        "logging: {level: INFO, format: json}\n"
        "monitoring: {enabled: false, platform: android}\n",
        encoding="utf-8",
    )
    (tmp_path / "sources.yml").write_text("sources: []\n", encoding="utf-8")
    (tmp_path / "ai.yml").write_text(
        "provider: null\nmodel: null\nrequest_timeout_seconds: 30\nmax_retries: 2\n"
        "analysis: {require_evidence_for_confirmed_claims: true, "
        "allow_unverified_changelog_claims: false}\n",
        encoding="utf-8",
    )
    assert load_runtime_settings(tmp_path).database_url == "sqlite:///custom/path.db"


def test_source_urls_cannot_embed_credentials(tmp_path: Path) -> None:
    (tmp_path / "crawler.yml").write_text(
        "project: {name: Crawler, owner: SP NET INC}\n"
        "storage: {snapshot_dir: data/snapshots, database_url: sqlite:///data/test.db}\n"
        "logging: {level: INFO, format: json}\n"
        "monitoring: {enabled: false, platform: android}\n",
        encoding="utf-8",
    )
    credentials = ":".join(("fixture-user", "fixture-password"))
    source_url = f"https://{credentials}@example.test"
    source_yaml = (
        f"sources: [{{id: source, name: Source, platform: android, url: '{source_url}'}}]\n"
    )
    (tmp_path / "sources.yml").write_text(source_yaml, encoding="utf-8")
    (tmp_path / "ai.yml").write_text(
        "provider: null\nmodel: null\nrequest_timeout_seconds: 30\nmax_retries: 2\n"
        "analysis: {require_evidence_for_confirmed_claims: true, "
        "allow_unverified_changelog_claims: false}\n",
        encoding="utf-8",
    )
    with pytest.raises(CrawlerError, match="sources.yml") as exc_info:
        validate_config(tmp_path)
    assert "fixture-password" not in str(exc_info.value)


def test_source_urls_reject_local_network_targets(tmp_path: Path) -> None:
    from nicegram_crawler.core.config.settings import SourceConfig

    with pytest.raises(ValueError, match="private, loopback"):
        SourceConfig.model_validate(
            {
                "id": "private",
                "name": "Private network source",
                "platform": "test",
                "collector_type": "website",
                "url": "http://127.0.0.1/admin",
            }
        )
