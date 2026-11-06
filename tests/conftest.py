from collections.abc import Iterator

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from nicegram_crawler.database.models import Base
from nicegram_crawler.database.session import create_database_engine, create_session_factory


@pytest.fixture
def engine() -> Iterator[Engine]:
    database_engine = create_database_engine(
        "sqlite://",  # in-memory SQLite shared by the test engine's single connection
    )
    Base.metadata.create_all(database_engine)
    yield database_engine
    Base.metadata.drop_all(database_engine)
    database_engine.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    factory = create_session_factory(engine)
    with factory() as database_session:
        yield database_session
