"""Pre-authorized budgets: capped, token-gated autonomous purchasing.

A budget is the buyer's standing order to their buying agent: spend up to
`total_limit` BAZ in trades of at most `per_trade_limit` BAZ each, optionally
locked to one listing, optionally auto-accepting task deliverables. The agent
authenticates each purchase with the one-time `grant_token` issued when the
budget was created — pre-authorization without a full authn/authz layer.

Spending is never stored on the budget: `committed` BAZ is derived from the
trades table (every non-refunded trade keeps consuming capacity, exactly
mirroring which escrow holds are still occupying the buyer's funds).
"""

from __future__ import annotations

import hmac
import uuid
from datetime import datetime

from sqlalchemy import update as sa_update
from sqlalchemy.orm import Session

from market.auth import get_buyer
from market.timeutil import utcnow
from market.trading.invoker import AgentInvoker, TaskConnector
from market.trading.models import Budget
from market.trading.schemas import (
    BudgetBuyRequest,
    BudgetCreate,
    BudgetView,
    CallCreate,
    TaskCreate,
    TradeView,
)
from market.trading.service import (
    TradingError,
    _get_active_listing,
    budget_committed_baz,
    create_call,
    create_task,
)

# Trades whose holds were refunded give their budget capacity back.
_CAPACITY_RELEASED_STATUSES = ("failed", "rejected", "canceled")


def _get_budget(session: Session, budget_id: str) -> Budget:
    budget = session.get(Budget, budget_id)
    if budget is None:
        raise TradingError("budget_not_found", f"no budget '{budget_id}'", 404)
    return budget


def committed_baz(session: Session, budget_id: str) -> int:
    """Sum of prices of the budget's non-refunded trades (holds still occupied)."""
    return budget_committed_baz(session, budget_id)


def _budget_view(session: Session, budget: Budget) -> BudgetView:
    spent = committed_baz(session, budget.id)
    return BudgetView(
        id=budget.id,
        buyer_ref=budget.buyer_ref,
        listing_id=budget.listing_id,
        per_trade_limit=budget.per_trade_limit,
        total_limit=budget.total_limit,
        auto_accept=budget.auto_accept,
        status=budget.status,  # type: ignore[arg-type]
        spent_baz=spent,
        remaining_baz=max(0, budget.total_limit - spent),
        created_at=budget.created_at,
        revoked_at=budget.revoked_at,
    )


def create_budget(
    session: Session, payload: BudgetCreate, *, now: datetime | None = None
) -> tuple[BudgetView, str]:
    """Create a budget; the grant token is returned once, only here."""
    now = now or utcnow()
    if payload.listing_id is not None:
        _get_active_listing(session, payload.listing_id)  # must exist and be active
    if payload.total_limit < payload.per_trade_limit:
        raise TradingError(
            "invalid_limits",
            "total_limit must be >= per_trade_limit (a budget that cannot fund "
            "a single permitted trade is a configuration mistake)",
            422,
        )
    budget = Budget(
        id=uuid.uuid4().hex,
        buyer_ref=payload.buyer_ref,
        listing_id=payload.listing_id,
        per_trade_limit=payload.per_trade_limit,
        total_limit=payload.total_limit,
        auto_accept=payload.auto_accept,
        grant_token=uuid.uuid4().hex,
        created_at=now,
        updated_at=now,
    )
    session.add(budget)
    session.flush()
    return _budget_view(session, budget), budget.grant_token


def get_budget(session: Session, budget_id: str) -> BudgetView:
    return _budget_view(session, _get_budget(session, budget_id))


def list_budgets(session: Session, *, limit: int = 100) -> list[BudgetView]:
    budgets = session.query(Budget).order_by(Budget.created_at.desc()).limit(limit)
    return [_budget_view(session, b) for b in budgets]


def revoke_budget(
    session: Session,
    budget_id: str,
    buyer_ref: str | None,
    *,
    now: datetime | None = None,
) -> BudgetView:
    """Stop new purchases under this budget. In-flight trades still terminate."""
    now = now or utcnow()
    budget = _get_budget(session, budget_id)
    if buyer_ref is not None and buyer_ref != budget.buyer_ref:
        raise TradingError(
            "wrong_buyer",
            f"budget '{budget.id}' belongs to buyer '{budget.buyer_ref}'",
            403,
        )
    if budget.status == "revoked":
        raise TradingError(
            "budget_revoked", f"budget '{budget.id}' is already revoked", 409
        )
    budget.status = "revoked"
    budget.revoked_at = now
    budget.updated_at = now
    return _budget_view(session, budget)


def buy_within_budget(
    session: Session,
    budget_id: str,
    payload: BudgetBuyRequest,
    invoker: AgentInvoker,
    connector: TaskConnector,
    *,
    seed_baz: int,
    now: datetime | None = None,
    public_url: str | None = None,
) -> TradeView:
    """Autonomous purchase: authorize against the budget, then trade as usual.

    Deliverable acceptance follows the budget's `auto_accept` policy inside the
    normal task lifecycle (see `trading.service`): no money rule is bypassed —
    holds, settles and refunds still run through the append-only ledger.
    """
    now = now or utcnow()
    budget = _get_budget(session, budget_id)
    if budget.status != "active":
        raise TradingError(
            "budget_revoked", f"budget '{budget.id}' is revoked; no new purchases", 409
        )
    if not hmac.compare_digest(payload.grant_token, budget.grant_token):
        raise TradingError(
            "budget_grant_rejected",
            f"grant token rejected for budget '{budget.id}'",
            403,
        )
    owner = get_buyer(session, budget.buyer_ref)
    if owner is not None and owner.disabled:
        # Delegated keys die with the identity: a disabled buyer's grant
        # tokens must not keep spending.
        raise TradingError(
            "buyer_disabled",
            f"buyer '{budget.buyer_ref}' is disabled; budget '{budget.id}' "
            "can no longer purchase (revocation remains available)",
            403,
        )

    if budget.listing_id is None and payload.listing_id is None:
        raise TradingError(
            "listing_required",
            "budget '{budget.id}' is not scoped to a listing; pass listing_id",
            422,
        )
    if (
        budget.listing_id is not None
        and payload.listing_id is not None
        and payload.listing_id != budget.listing_id
    ):
        raise TradingError(
            "budget_scope",
            f"budget '{budget.id}' is scoped to listing '{budget.listing_id}'",
            409,
        )
    listing_id = budget.listing_id or payload.listing_id

    # Serialize concurrent purchases on this budget: a no-op UPDATE takes the
    # row lock in PostgreSQL (held to commit); SQLite serializes writers
    # anyway. The authoritative over-spend guard is the post-hold re-check in
    # `trading.service` — this lock just narrows the race window.
    session.execute(
        sa_update(Budget).where(Budget.id == budget.id).values(updated_at=now)
    )

    listing = _get_active_listing(session, listing_id)
    if listing.price_amount > budget.per_trade_limit:
        raise TradingError(
            "budget_per_trade_exceeded",
            f"listing '{listing.id}' costs {listing.price_amount} BAZ; budget "
            f"'{budget.id}' allows at most {budget.per_trade_limit} BAZ per trade",
            422,
        )
    committed = committed_baz(session, budget.id)
    if committed + listing.price_amount > budget.total_limit:
        raise TradingError(
            "budget_exhausted",
            f"budget '{budget.id}' has {budget.total_limit - committed} BAZ of "
            f"capacity left; this purchase costs {listing.price_amount} BAZ",
            422,
        )

    if listing.pricing_model == "per_call":
        return create_call(
            session,
            CallCreate(
                listing_id=listing.id, buyer_ref=budget.buyer_ref, input=payload.input
            ),
            invoker,
            seed_baz=seed_baz,
            now=now,
            budget=budget,
        )
    return create_task(
        session,
        TaskCreate(
            listing_id=listing.id, buyer_ref=budget.buyer_ref, input=payload.input
        ),
        connector,
        seed_baz=seed_baz,
        now=now,
        budget=budget,
        public_url=public_url,
    )


__all__ = [
    "buy_within_budget",
    "committed_baz",
    "create_budget",
    "get_budget",
    "list_budgets",
    "revoke_budget",
]
