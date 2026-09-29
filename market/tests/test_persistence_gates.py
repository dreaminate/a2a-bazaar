"""Pluggable persistence: money-gate DDL ships for every supported dialect.

SQLite is exercised end-to-end by the ledger gate tests; here we pin the
PostgreSQL dialect pack itself (same promises, dialect-appropriate DDL) so a
refactor cannot silently drop database-level gates for either backend.
"""

from __future__ import annotations

from market.trading.ledger import (
    _POSTGRES_GATES,
    _SHARED_GATES,
    _SQLITE_GATES,
    install_money_gates,
)


def test_sqlite_gates_reject_update_and_delete() -> None:
    joined = " ".join(_SQLITE_GATES)
    assert "BEFORE UPDATE" in joined and "BEFORE DELETE" in joined
    assert "RAISE(ABORT" in joined


def test_postgres_gates_reject_update_and_delete() -> None:
    joined = " ".join(_POSTGRES_GATES)
    assert "bazaar_ledger_append_only" in joined
    assert "RAISE EXCEPTION" in joined
    assert "BEFORE UPDATE ON ledger_entries" in joined
    assert "BEFORE DELETE ON ledger_entries" in joined
    # Trigger creation is preceded by DROP TRIGGER IF EXISTS (idempotent install).
    assert joined.count("DROP TRIGGER IF EXISTS") == 2


def test_shared_partial_unique_indexes_are_portable() -> None:
    joined = " ".join(_SHARED_GATES).lower()
    assert "unique index" in joined
    assert "where entry_type = 'hold'" in joined
    assert "where entry_type in ('settle', 'refund')" in joined
    # No dialect-specific syntax smuggled into the shared pack.
    assert "raise" not in joined and "pragma" not in joined


def test_unknown_dialect_falls_back_to_shared_gates() -> None:
    class SpoofDialect:
        name = "totally-unknown"

    executed: list[str] = []

    class RecorderConnection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, statement):
            executed.append(statement)

    class SpoofEngine:  # install_money_gates ducks on dialect + begin()
        dialect = SpoofDialect()

        def begin(self):
            return RecorderConnection()

    install_money_gates(SpoofEngine())  # type: ignore[arg-type]
    assert executed  # only the shared portable indexes
    assert all("CREATE UNIQUE INDEX" in str(s) for s in executed)
