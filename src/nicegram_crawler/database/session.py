"""SQLAlchemy engine and session factories with SQLite foreign keys enabled."""

from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from nicegram_crawler.core.config import load_runtime_settings


def create_database_engine(database_url: str | None = None) -> Engine:
    """Create an engine and ensure relative SQLite parent directories exist."""
    url = database_url or load_runtime_settings().database_url
    if url.startswith("sqlite:") and ":memory:" not in url:
        path_part = url.removeprefix("sqlite:///")
        if path_part and not path_part.startswith("/"):
            Path(path_part).parent.mkdir(parents=True, exist_ok=True)
        elif path_part.startswith("/"):
            Path(path_part).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, future=True)
    if url.startswith("sqlite:"):

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(dbapi_connection: object, _: object) -> None:
            cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Build a typed session factory with transaction boundaries explicit at call sites."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)
