"""Database engine and session wiring for the market service.

The engine is built per-`Settings` and attached to `app.state` in
`market.main.create_app`; routes resolve a session through the
`session_dependency` FastAPI dependency.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    """Shared declarative base for all market models."""

if TYPE_CHECKING:
    from market.config import Settings


def make_engine(settings: Settings):
    # connect_args suits SQLite's single-connection nature; harmless elsewhere.
    is_sqlite = settings.db_url.startswith("sqlite")
    return create_engine(
        settings.db_url,
        connect_args={"check_same_thread": False} if is_sqlite else {},
    )


def make_session_factory(engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def create_all(engine) -> None:
    Base.metadata.create_all(engine)


class SessionFactory:
    """Callable wrapper so FastAPI dependencies can yield sessions."""

    def __init__(self, factory: sessionmaker[Session]) -> None:
        self._factory = factory

    def __call__(self) -> Iterator[Session]:
        session = self._factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def open(self) -> Session:
        """Direct session handle for scripts and tests."""
        return self._factory()
