"""Append-only mock-currency ledger: appends, balances, integrity, DB gates.

Money truth lives exclusively in `ledger_entries`. Balances are derived
projections (credits minus debits); nothing ever mutates an entry after
insert. `install_money_gates` pushes that promise into the database itself
with UPDATE/DELETE-rejecting triggers and partial unique indexes enforcing
"one hold / one settle / one refund per trade".
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from market.timeutil import utcnow
from market.trading.models import LedgerEntry

logger = logging.getLogger(__name__)

CURRENCY = "BAZ"

# --- Dialect-specific money gates --------------------------------------------
# The ledger's promises are pushed into the DATABASE itself: UPDATE/DELETE are
# rejected by triggers and partial unique indexes enforce "one hold and one
# terminal entry per trade". SQLite is the zero-config default; PostgreSQL is
# supported for real deployments (same semantics, dialect-appropriate DDL).

_SQLITE_GATES: tuple[str, ...] = (
    """
    CREATE TRIGGER IF NOT EXISTS ledger_entries_no_update
    BEFORE UPDATE ON ledger_entries
    BEGIN
        SELECT RAISE(ABORT, 'ledger_entries is append-only');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS ledger_entries_no_delete
    BEFORE DELETE ON ledger_entries
    BEGIN
        SELECT RAISE(ABORT, 'ledger_entries is append-only');
    END
    """,
)

_POSTGRES_GATES: tuple[str, ...] = (
    """
    CREATE OR REPLACE FUNCTION bazaar_ledger_append_only() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'ledger_entries is append-only';
    END;
    $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS ledger_entries_no_update ON ledger_entries",
    """
    CREATE TRIGGER ledger_entries_no_update BEFORE UPDATE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION bazaar_ledger_append_only()
    """,
    "DROP TRIGGER IF EXISTS ledger_entries_no_delete ON ledger_entries",
    """
    CREATE TRIGGER ledger_entries_no_delete BEFORE DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION bazaar_ledger_append_only()
    """,
)

# Portable across both dialects: partial unique indexes use the same syntax.
_SHARED_GATES: tuple[str, ...] = (
    # A trade holds at most once, and terminates at most once: a single
    # partial unique index over settle+refund rejects double settle, double
    # refund, AND settle-after-refund (or vice versa) at the database level.
    """
    CREATE UNIQUE INDEX IF NOT EXISTS ledger_hold_once
    ON ledger_entries (trade_id) WHERE entry_type = 'hold'
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS ledger_terminal_once
    ON ledger_entries (trade_id) WHERE entry_type IN ('settle', 'refund')
    """,
)


def install_money_gates(engine: Engine) -> None:
    """Create the append-only triggers and per-trade uniqueness indexes.

    Dispatches on the engine dialect: SQLite and PostgreSQL get full
    database-level gates; anything else logs a warning and installs only the
    portable indexes (application-level rules in `trading.service` and the
    ledger's own append path still apply everywhere).
    """
    dialect = engine.dialect.name
    ddl: tuple[str, ...]
    if dialect == "sqlite":
        ddl = _SQLITE_GATES + _SHARED_GATES
    elif dialect == "postgresql":
        ddl = _POSTGRES_GATES + _SHARED_GATES
    else:  # pragma: no cover - no other dialect shipped today
        logger.warning(
            "no trigger-based money gates for dialect '%s'; "
            "relying on application-level enforcement",
            dialect,
        )
        ddl = _SHARED_GATES
    with engine.begin() as conn:
        for statement in ddl:
            conn.execute(text(statement))


def append_entry(
    session: Session,
    *,
    entry_type: str,
    amount: int,
    debit: tuple[str, str],
    credit: tuple[str, str],
    trade_id: str | None = None,
    memo: str = "",
    now: datetime | None = None,
) -> LedgerEntry:
    """The only write path into the ledger. Flushes to surface unique violations."""
    if amount <= 0:
        raise ValueError("ledger amounts must be positive integers")
    entry = LedgerEntry(
        id=uuid.uuid4().hex,
        entry_type=entry_type,
        currency=CURRENCY,
        amount=amount,
        trade_id=trade_id,
        debit_kind=debit[0],
        debit_ref=debit[1],
        credit_kind=credit[0],
        credit_ref=credit[1],
        memo=memo[:300],
        created_at=now or utcnow(),
    )
    session.add(entry)
    session.flush()
    return entry


def account_balance(session: Session, kind: str, ref: str) -> int:
    """Derived balance: credits - debits over every entry touching the account."""
    rows = session.query(LedgerEntry).filter(
        (LedgerEntry.credit_kind == kind) & (LedgerEntry.credit_ref == ref)
        | (LedgerEntry.debit_kind == kind) & (LedgerEntry.debit_ref == ref)
    ).all()
    balance = 0
    for e in rows:
        if e.credit_kind == kind and e.credit_ref == ref:
            balance += e.amount
        if e.debit_kind == kind and e.debit_ref == ref:
            balance -= e.amount
    return balance


def list_entries(session: Session, *, limit: int = 200) -> list[LedgerEntry]:
    return list(
        session.query(LedgerEntry).order_by(LedgerEntry.seq.desc()).limit(limit)
    )


@dataclass
class VerifyReport:
    ok: bool
    violations: list[str]
    checked_entries: int
    checked_accounts: int

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "violations": self.violations,
            "checked_entries": self.checked_entries,
            "checked_accounts": self.checked_accounts,
        }


def verify_ledger(session: Session) -> VerifyReport:
    """Global integrity invariants of the mock-currency ledger.

    1. No account may go negative.
    2. Every terminal trade's escrow nets to exactly zero (money left escrow).
    3. A trade settles and refunds at most once, never both.
    """
    violations: list[str] = []
    entries = session.query(LedgerEntry).order_by(LedgerEntry.seq).all()

    accounts: set[tuple[str, str]] = set()
    for e in entries:
        accounts.add((e.debit_kind, e.debit_ref))
        accounts.add((e.credit_kind, e.credit_ref))

    for kind, ref in sorted(accounts):
        if kind == "issuer":
            continue  # the mock issuer may "spend" infinitely (mint source)
        bal = account_balance(session, kind, ref)
        if bal < 0:
            violations.append(f"negative balance: {kind}:{ref} = {bal}")

    by_trade: dict[str, list[LedgerEntry]] = {}
    for e in entries:
        if e.trade_id and e.entry_type in ("hold", "settle", "refund"):
            by_trade.setdefault(e.trade_id, []).append(e)

    from market.trading.models import Trade

    for trade_id, trade_entries in by_trade.items():
        trade = session.get(Trade, trade_id)
        holds = [e for e in trade_entries if e.entry_type == "hold"]
        settles = [e for e in trade_entries if e.entry_type == "settle"]
        refunds = [e for e in trade_entries if e.entry_type == "refund"]
        if len(holds) > 1:
            violations.append(f"trade {trade_id}: {len(holds)} holds")
        if len(settles) > 1:
            violations.append(f"trade {trade_id}: {len(settles)} settles")
        if len(refunds) > 1:
            violations.append(f"trade {trade_id}: {len(refunds)} refunds")
        if settles and refunds:
            violations.append(f"trade {trade_id}: settled AND refunded")
        if trade is not None and trade.status in (
            "accepted", "rejected", "succeeded", "failed", "canceled",
        ):
            escrow = account_balance(session, "escrow", trade_id)
            if escrow != 0:
                violations.append(
                    f"terminal trade {trade_id}: escrow residue {escrow} BAZ"
                )

    return VerifyReport(
        ok=not violations,
        violations=violations,
        checked_entries=len(entries),
        checked_accounts=len(accounts),
    )
