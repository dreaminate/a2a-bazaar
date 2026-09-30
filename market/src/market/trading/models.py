"""SQLAlchemy models for trades and the append-only mock-currency ledger."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from market.db import Base
from market.timeutil import utcnow

# --- Trade lifecycle -------------------------------------------------------
# call:  pending -> succeeded | failed            (terminal)
# task:  submitted -> working -> completed
#        completed -> accepted | rejected         (terminal)
#        submitted | working | input_required -> canceled   (terminal, refund
#        — the buyer's exit for tasks that will never deliver)
# INPUT_REQUIRED is mirrored verbatim from the A2A task state: the seller
# asked for input the market cannot answer programmatically, so the trade
# parks there (visible, cancelable, TTL-covered). The seller may resume
# (WORKING), finish on its own (completed — incl. failed/canceled seller
# states surfacing as rejectable deliverables), or be canceled by the buyer.

CALL_STATUSES = ("pending", "succeeded", "failed")
TASK_STATUSES = (
    "submitted",
    "working",
    "input_required",
    "completed",
    "accepted",
    "rejected",
    "canceled",
)
TERMINAL_STATUSES = ("succeeded", "failed", "accepted", "rejected", "canceled")

# Allowed forward transitions; anything else is an invalid jump. Invariant
# (tested): the keys are exactly TASK_STATUSES and every target is one too.
TASK_TRANSITIONS: dict[str, set[str]] = {
    "submitted": {"working", "canceled"},
    "working": {"completed", "canceled", "input_required"},
    "input_required": {"working", "completed", "canceled"},
    "completed": {"accepted", "rejected"},
    "accepted": set(),
    "rejected": set(),
    "canceled": set(),
}


class Trade(Base):
    __tablename__ = "trades"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))  # call | task
    status: Mapped[str] = mapped_column(String(20), index=True)
    listing_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("listings.id"), index=True
    )
    buyer_ref: Mapped[str] = mapped_column(String(100), index=True)
    # Set when the purchase was made autonomously under a pre-authorized budget.
    budget_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    # Ordered trace of the seller's A2A stream for this trade, e.g.
    # ["task:working", "artifact", "status:completed"] (v0.2 streaming).
    events_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # SHA-256 digest of the per-trade A2A push-notification token: the seller
    # presents it (X-A2A-Notification-Token) when POSTing task updates to the
    # market webhook. Null when the trade was created without push configured.
    push_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Price snapshot at trade creation; later listing edits don't touch open trades.
    pricing_model: Mapped[str] = mapped_column(String(20))
    price_amount: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8))
    input_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Seller-side A2A task binding (per_task trades driven via tasks/get).
    seller_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    seller_endpoint: Mapped[str | None] = mapped_column(String(500), nullable=True)
    accept_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reject_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --- Ledger ----------------------------------------------------------------
# Append-only double-entry records in mock sandbox currency (BAZ).
#   mint    : issuer -> buyer        (seed grant)
#   hold    : buyer  -> escrow(t)    (funds frozen at trade creation)
#   settle  : escrow(t) -> seller    (only after acceptance / call success)
#   refund  : escrow(t) -> buyer     (rejection or failed call)
# UPDATE and DELETE are rejected by database triggers (see ledger.install_money_gates);
# one hold / one settle / one refund per trade are enforced by partial unique indexes.

ENTRY_TYPES = ("mint", "hold", "settle", "refund")
ACCOUNT_KINDS = ("buyer", "seller", "escrow", "issuer")


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        # Same account cannot be both sides of one entry.
        UniqueConstraint("seq", name="uq_ledger_seq"),
        Index("ix_ledger_debit_ref", "debit_ref"),
        Index("ix_ledger_credit_ref", "credit_ref"),
    )

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(32), unique=True)
    entry_type: Mapped[str] = mapped_column(String(10))
    currency: Mapped[str] = mapped_column(String(8))
    amount: Mapped[int] = mapped_column(Integer)
    trade_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    debit_kind: Mapped[str] = mapped_column(String(10))
    debit_ref: Mapped[str] = mapped_column(String(100))
    credit_kind: Mapped[str] = mapped_column(String(10))
    credit_ref: Mapped[str] = mapped_column(String(100))
    memo: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --- Pre-authorized budgets --------------------------------------------------
# A budget is what a buyer hands to their (autonomous) buying agent: spend up
# to `total_limit` BAZ, at most `per_trade_limit` BAZ per trade, optionally
# restricted to one listing, optionally auto-accepting task deliverables.
# `grant_token` is the bearer secret the agent presents on every purchase.
# Spending is derived from trades, never stored: a budget's committed BAZ is
# the sum of prices of its non-refunded trades (failed/rejected trades gave
# their held funds back, so they no longer consume budget capacity).

BUDGET_STATUSES = ("active", "revoked")


class Buyer(Base):
    """A claimed buyer identity: the root credential behind money operations.

    Claiming is opt-in and one-way. Unclaimed buyer refs keep working key-free
    (the zero-setup demo posture); once a ref appears here, every
    money-affecting operation for it must present the matching API token.
    Only the SHA-256 digest of the token is stored.
    """

    __tablename__ = "buyers"

    ref: Mapped[str] = mapped_column(String(100), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    # Compromise response: a disabled buyer cannot spend, accept, or buy via
    # delegated grant tokens — but may still REVOKE budgets (stops spending).
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Budget(Base):
    __tablename__ = "budgets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    buyer_ref: Mapped[str] = mapped_column(String(100), index=True)
    # None = the agent may buy from ANY active listing within the limits.
    listing_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("listings.id"), nullable=True, index=True
    )
    per_trade_limit: Mapped[int] = mapped_column(Integer)
    total_limit: Mapped[int] = mapped_column(Integer)
    # When True, completed task deliverables are accepted (and settled)
    # automatically — the whole point of pre-authorization. When False the
    # budget caps spending but the buyer still accepts deliveries by hand.
    auto_accept: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(10), index=True, default="active")
    grant_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
