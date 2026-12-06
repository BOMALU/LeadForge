"""Shared pytest fixtures."""

from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

import app.db.models  # noqa: F401
from app.db.base import Base
from app.db.session import create_db_engine


@pytest.fixture()
def db_session(tmp_path: Path) -> Session:
    """Provide a clean isolated SQLite database session per test."""
    db_file = tmp_path / "test_leadforge.db"
    engine = create_db_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
