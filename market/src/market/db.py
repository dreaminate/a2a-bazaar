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


def add_missing_sqlite_columns(engine, table: str, columns: dict[str, str]) -> None:
    """Lightweight in-place upgrade for pre-existing SQLite databases.

    v0.1 shipped without a migration tool; new nullable columns added in later
    versions are appended here so a local `market.db` keeps working across
    upgrades. Fresh databases get the columns from `create_all` and are
    untouched by this pass.
    """
    if not str(engine.url).startswith("sqlite"):
        return
    with engine.begin() as conn:
        existing = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
        for column, ddl_type in columns.items():
            if column not in existing:
                conn.exec_driver_sql(
                    f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}"
                )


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
