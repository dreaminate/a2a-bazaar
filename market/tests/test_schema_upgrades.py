"""In-place SQLite column upgrades for pre-existing databases."""

from __future__ import annotations

import sqlite3

from market.config import Settings
from market.db import add_missing_sqlite_columns, make_engine


def test_missing_columns_are_added_idempotently(tmp_path) -> None:
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE trades (id TEXT PRIMARY KEY, kind TEXT)")
    conn.commit()
    conn.close()

    engine = make_engine(Settings(db_url=f"sqlite:///{db}"))
    add_missing_sqlite_columns(
        engine, "trades", {"budget_id": "VARCHAR(32)", "events_json": "TEXT"}
    )
    with engine.connect() as c:
        cols = {row[1] for row in c.exec_driver_sql("PRAGMA table_info(trades)")}
    assert {"id", "kind", "budget_id", "events_json"} <= cols

    # Second run is a no-op (idempotent), and existing columns are untouched.
    add_missing_sqlite_columns(
        engine, "trades", {"budget_id": "VARCHAR(32)", "events_json": "TEXT"}
    )
    with engine.connect() as c:
        cols2 = {row[1] for row in c.exec_driver_sql("PRAGMA table_info(trades)")}
    assert cols2 == cols


def test_non_sqlite_engines_are_skipped() -> None:
    # A postgres-style URL is skipped without touching anything.
    from sqlalchemy.engine.url import make_url

    class FakePgEngine:
        url = make_url("postgresql+psycopg://u:p@h/db")

    add_missing_sqlite_columns(FakePgEngine(), "trades", {"x": "TEXT"})  # no-op
