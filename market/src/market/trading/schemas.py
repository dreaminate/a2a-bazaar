"""Pydantic schemas for the trading API surface."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TradeKind = Literal["call", "task"]
TaskEventType = Literal["started", "completed"]


class CallCreate(BaseModel):
    listing_id: str
    buyer_ref: str = "demo-buyer"
    input: Any = None


class TaskCreate(BaseModel):
    listing_id: str
    buyer_ref: str = "demo-buyer"
    input: Any = None


class TaskEvent(BaseModel):
    """Seller-side push driving the async task lifecycle."""

    type: TaskEventType
    result: Any = None


class AcceptRequest(BaseModel):
    buyer_ref: str | None = None
    note: str | None = None


class RejectRequest(BaseModel):
    buyer_ref: str | None = None
    reason: str | None = None


class TradeView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: TradeKind
    status: str
    listing_id: str
    buyer_ref: str
    pricing_model: str
    price_amount: int
    currency: str
    input: Any = None
    result: Any = None
    error: str | None = None
    accept_note: str | None = None
    reject_reason: str | None = None
    created_at: datetime
    updated_at: datetime


class TradeListResponse(BaseModel):
    items: list[TradeView]
    total: int


class AccountView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: str
    kind: Literal["buyer", "seller"]
    balance: int
    currency: str


class LedgerEntryView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seq: int
    id: str
    entry_type: str
    currency: str
    amount: int
    trade_id: str | None
    debit: str
    credit: str
    memo: str
    created_at: datetime


class LedgerListResponse(BaseModel):
    items: list[LedgerEntryView]
    total: int


class VerifyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    violations: list[str] = Field(default_factory=list)
    checked_entries: int
    checked_accounts: int
