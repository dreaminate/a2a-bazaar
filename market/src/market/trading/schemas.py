"""Pydantic schemas for the trading API surface."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TradeKind = Literal["call", "task"]


class CallCreate(BaseModel):
    listing_id: str
    buyer_ref: str = "demo-buyer"
    input: Any = None


class TaskCreate(BaseModel):
    listing_id: str
    buyer_ref: str = "demo-buyer"
    input: Any = None


class AcceptRequest(BaseModel):
    buyer_ref: str | None = None
    note: str | None = None


class RejectRequest(BaseModel):
    buyer_ref: str | None = None
    reason: str | None = None


class CancelRequest(BaseModel):
    """Buyer cancel for a stuck submitted/working task trade (refund path)."""

    buyer_ref: str | None = None
    reason: str | None = None


class TaskInputRequest(BaseModel):
    """The buyer's answer to a seller task parked in input_required."""

    buyer_ref: str | None = None
    input: Any = None


class TradeView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: TradeKind
    status: str
    listing_id: str
    buyer_ref: str
    budget_id: str | None = None
    pricing_model: str
    price_amount: int
    currency: str
    input: Any = None
    result: Any = None
    error: str | None = None
    # Ordered seller A2A stream trace (v0.2), e.g. ["task:working", "artifact",
    # "status:completed"]; empty when no events were captured.
    a2a_events: list[str] = Field(default_factory=list)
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


# --- Pre-authorized budgets ---------------------------------------------------


class BudgetCreate(BaseModel):
    """Standing order for a buying agent. The grant token is issued once."""

    buyer_ref: str = Field(min_length=1, max_length=100)
    listing_id: str | None = Field(
        default=None, description="None = the agent may buy from any active listing"
    )
    per_trade_limit: int = Field(gt=0)
    total_limit: int = Field(gt=0)
    auto_accept: bool = True


class BudgetView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    buyer_ref: str
    listing_id: str | None
    per_trade_limit: int
    total_limit: int
    auto_accept: bool
    status: Literal["active", "revoked"]
    spent_baz: int
    remaining_baz: int
    created_at: datetime
    revoked_at: datetime | None = None


class BudgetGrantView(BudgetView):
    """Creation response: the grant token appears here and nowhere else."""

    grant_token: str


class BudgetBuyRequest(BaseModel):
    """What the buyer's agent presents to purchase under a budget."""

    grant_token: str
    listing_id: str | None = None
    input: Any = None


class BudgetRevokeRequest(BaseModel):
    buyer_ref: str | None = None


class BudgetListResponse(BaseModel):
    items: list[BudgetView]
    total: int


# --- Buyer identities ----------------------------------------------------------


class BuyerCreate(BaseModel):
    ref: str = Field(min_length=1, max_length=100)


class BuyerView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: str
    claimed: bool
    disabled: bool = False
    created_at: datetime | None = None


class BuyerGrantView(BuyerView):
    """Registration response: the API token appears here and nowhere else."""

    api_token: str
