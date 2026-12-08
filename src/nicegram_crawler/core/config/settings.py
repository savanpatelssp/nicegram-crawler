"""Runtime settings and validation for non-secret YAML configuration."""

import ipaddress
import re
import warnings
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from nicegram_crawler.core.exceptions import CrawlerError


class RuntimeSettings(BaseSettings):
    """Environment-backed settings; secrets are optional until integrations are enabled."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = Field(default="sqlite:///data/nicegram-crawler.db", min_length=1)
    runtime_env: str = "development"
    log_level: str = "INFO"
    telegram_bot_token: str | None = None
    telegram_channel_crawler_id: str | None = None
    # Deprecated environment alias retained for existing public changelog setups.
    telegram_channel_changelog_id: str | None = None
    telegram_channel_system_logs_id: str | None = None
    telegram_channel_watchtower_id: str | None = None
    telegram_channel_intelligence_id: str | None = None
    telegram_channel_review_desk_id: str | None = None
    ai_provider_api_key: str | None = None
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    gemini_api_key: str | None = None
    github_token: str | None = None

    @field_validator(
        "telegram_channel_crawler_id",
        "telegram_channel_changelog_id",
        "telegram_channel_system_logs_id",
        "telegram_channel_watchtower_id",
        "telegram_channel_intelligence_id",
        "telegram_channel_review_desk_id",
        mode="before",
    )
    @classmethod
    def validate_telegram_destination(cls, value: object) -> str | None:
        if value is None:
            return None
        destination = str(value).strip()
        if not destination:
            return None
        if len(destination) > 255 or not re.fullmatch(r"-?\d+|@[A-Za-z0-9_]{5,32}", destination):
            raise ValueError("Telegram destination must be a chat ID or @channel username.")
        return destination

    @model_validator(mode="after")
    def warn_on_conflicting_public_destinations(self) -> "RuntimeSettings":
        if (
            self.telegram_channel_crawler_id
            and self.telegram_channel_changelog_id
            and self.telegram_channel_crawler_id != self.telegram_channel_changelog_id
        ):
            warnings.warn(
                "TELEGRAM_CHANNEL_CRAWLER_ID and TELEGRAM_CHANNEL_CHANGELOG_ID are both "
                "configured with different destinations; using TELEGRAM_CHANNEL_CRAWLER_ID.",
                UserWarning,
                stacklevel=2,
            )
        return self

    @field_validator("log_level")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        normalized = value.upper()
        if normalized not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("log_level must be DEBUG, INFO, WARNING, ERROR, or CRITICAL.")
        return normalized


class ProjectConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    owner: str


class StorageConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_dir: Path
    database_url: str = Field(min_length=1)


class LoggingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: str = "INFO"
    format: str = "json"


class MonitoringConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    platform: str = "android"
    max_concurrency: int = Field(default=3, ge=1, le=20)
    request_timeout_seconds: float = Field(default=20, ge=1, le=120)
    max_github_pages: int = Field(default=3, ge=1, le=10)


class CrawlerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: ProjectConfig
    storage: StorageConfig
    logging: LoggingConfig
    monitoring: MonitoringConfig


class SourcesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: list["SourceConfig"] = Field(default_factory=list)


class SourceConfig(BaseModel):
    """A configured public source; credentials and private URLs are not accepted here."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=300)
    platform: str = Field(min_length=1, max_length=80)
    collector_type: Literal["github_repository", "website", "app_store"]
    url: AnyHttpUrl
    enabled: bool = False
    poll_interval_seconds: int = Field(default=86400, ge=300, le=604800)
    max_download_bytes: int = Field(default=268_435_456, ge=1024, le=1_073_741_824)
    max_response_bytes: int = Field(default=5_242_880, ge=1024, le=20_971_520)
    options: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def disallow_url_credentials(self) -> "SourceConfig":
        if self.url.username is not None or self.url.password is not None:
            raise ValueError("Source URLs must not contain embedded credentials.")
        host = (self.url.host or "").lower().rstrip(".")
        if host in {"localhost", "localhost.localdomain"} or host.endswith(
            (".localhost", ".local", ".internal", ".lan", ".home")
        ):
            raise ValueError("Source URLs must reference public hosts, not local network names.")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and not address.is_global:
            raise ValueError(
                "Source URLs must not target private, loopback, or reserved IP addresses."
            )
        return self


class AnalysisConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    require_evidence_for_confirmed_claims: bool
    allow_unverified_changelog_claims: bool


class AIConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str | None = None
    model: str | None = None
    base_url: AnyHttpUrl | None = None
    request_timeout_seconds: float = Field(gt=0)
    max_retries: int = Field(ge=0, le=10)
    analysis: AnalysisConfig


class TelegramConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["DRY_RUN", "ENABLED"] = "DRY_RUN"
    internal_mode: Literal["DRY_RUN", "ENABLED"] = "DRY_RUN"
    parse_mode: Literal["HTML"] = "HTML"
    max_attempts: int = Field(default=3, ge=1, le=10)
    max_delay_seconds: float = Field(default=30, ge=0, le=300)


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CrawlerError(f"Cannot read configuration file {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise CrawlerError(f"Invalid YAML syntax in {path}.") from exc
    if not isinstance(parsed, dict):
        raise CrawlerError(f"Configuration file {path} must contain a YAML mapping.")
    return parsed


def validate_config(config_dir: Path) -> tuple[CrawlerConfig, SourcesConfig, AIConfig]:
    """Load and validate all Phase 0 YAML files with clear file-specific errors."""
    loaded: list[BaseModel] = []
    models: tuple[type[BaseModel], ...] = (CrawlerConfig, SourcesConfig, AIConfig)
    names = ("crawler.yml", "sources.yml", "ai.yml")
    for filename, model in zip(names, models, strict=True):
        path = config_dir / filename
        try:
            loaded.append(model.model_validate(_read_yaml(path)))
        except ValidationError as exc:
            details = _validation_summary(exc)
            raise CrawlerError(f"Invalid configuration in {path}: {details}") from exc
    return loaded[0], loaded[1], loaded[2]  # type: ignore[return-value]


def load_runtime_settings(config_dir: Path = Path("config")) -> RuntimeSettings:
    """Read environment-backed runtime settings without printing secret values."""
    try:
        crawler_config, _, _ = validate_config(config_dir)
        settings = RuntimeSettings()
        explicit_fields = settings.model_fields_set
        if "database_url" not in explicit_fields:
            settings.database_url = crawler_config.storage.database_url
        if "log_level" not in explicit_fields:
            settings.log_level = crawler_config.logging.level
        return settings
    except ValidationError as exc:
        raise CrawlerError(f"Invalid runtime settings: {_validation_summary(exc)}") from exc


def load_telegram_config(config_dir: Path = Path("config")) -> TelegramConfig:
    """Read non-secret publication mode; token and channel come only from environment."""
    path = config_dir / "telegram.yml"
    try:
        return TelegramConfig.model_validate(_read_yaml(path))
    except ValidationError as exc:
        raise CrawlerError(f"Invalid configuration in {path}: {_validation_summary(exc)}") from exc


def _validation_summary(error: ValidationError) -> str:
    """Format errors without echoing rejected input values such as credentials."""
    return "; ".join(
        f"{'.'.join(str(part) for part in detail['loc'])}: {detail['msg']}"
        for detail in error.errors(include_input=False)
    )
