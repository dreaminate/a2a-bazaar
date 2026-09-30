"""Trading business rules: calls, tasks, acceptance, settlement discipline.

Money rules enforced here (each adversarially tested):
- Funds are held (frozen) at trade creation; no hold, no trade.
- Tasks settle ONLY after buyer acceptance; calls settle only after a
  successful seller invocation.
- Every trade settles or refunds at most once (backed by DB unique indexes).
- Buyer balances never go negative (insufficient funds -> rejected trade).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from market.registry.models import Listing
from market.registry.service import LISTING_DELISTED
from market.timeutil import as_utc, utcnow
from market.trading.invoker import AgentInvoker, TaskConnector
from market.trading.ledger import account_balance, append_entry
from market.trading.models import TASK_TRANSITIONS, Budget, Trade
from market.trading.schemas import (
    AcceptRequest,
    CallCreate,
    CancelRequest,
    RejectRequest,
    TaskCreate,
    TaskInputRequest,
    TradeView,
)


class TradingError(Exception):
    def __init__(self, code: str, message: str, http_status: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def _buyer_account(ref: str) -> tuple[str, str]:
    return ("buyer", ref)


def _seller_account(listing_id: str) -> tuple[str, str]:
    return ("seller", f"listing:{listing_id}")


def _escrow_account(trade_id: str) -> tuple[str, str]:
    return ("escrow", trade_id)


def _get_trade(session: Session, trade_id: str) -> Trade:
    trade = session.get(Trade, trade_id)
    if trade is None:
        raise TradingError("trade_not_found", f"no trade '{trade_id}'", 404)
    return trade


def _get_active_listing(session: Session, listing_id: str) -> Listing:
    listing = session.get(Listing, listing_id)
    if listing is None:
        raise TradingError("listing_not_found", f"no listing '{listing_id}'", 404)
    if listing.status == LISTING_DELISTED:
        raise TradingError(
            "listing_delisted", f"listing '{listing_id}' is delisted", 410
        )
    return listing


def _ensure_buyer_funded(
    session: Session, buyer_ref: str, price: int, *, seed_baz: int, now: datetime
) -> None:
    """Auto-seed new buyers with mock currency, then check spending room."""
    balance = account_balance(session, *_buyer_account(buyer_ref))
    if balance == 0 and seed_baz > 0:
        append_entry(
            session,
            entry_type="mint",
            amount=seed_baz,
            debit=("issuer", "mint"),
            credit=_buyer_account(buyer_ref),
            memo=f"auto-seed for new buyer '{buyer_ref}'",
            now=now,
        )
        balance = seed_baz
    if balance < price:
        raise TradingError(
            "insufficient_funds",
            f"buyer '{buyer_ref}' has {balance} BAZ available, trade costs {price} BAZ",
            422,
        )


def budget_committed_baz(session: Session, budget_id: str) -> int:
    """Sum of prices of the budget's non-refunded trades (holds still occupied).

    Lives here (not in `budgets.py`) so the trade-creation paths can re-check
    capacity AFTER inserting their hold — the authoritative close for the
    concurrent-purchase race.
    """
    trades = session.query(Trade).filter(Trade.budget_id == budget_id).all()
    return sum(
        t.price_amount
        for t in trades
        if t.status not in ("failed", "rejected", "canceled")
    )


def _reject_overspent_budget(
    session: Session, trade: Trade, budget: Budget, *, now: datetime
) -> TradeView:
    """Compensating action when a concurrent purchase overshot total_limit.

    The pre-check in `budgets.buy_within_budget` is advisory; this post-hold
    re-check is authoritative. The hold is refunded, so the buyer is whole and
    the budget's capacity is restored."""
    trade.status = "failed"
    trade.error = (
        "budget capacity exceeded at commit time "
        "(a concurrent purchase raced the pre-check)"
    )
    _refund(session, trade, memo="budget capacity overshot", now=now)
    return _trade_view(trade)


def _new_trade(
    session: Session,
    *,
    kind: str,
    status: str,
    listing: Listing,
    buyer_ref: str,
    input_payload: object,
    now: datetime,
    budget: Budget | None = None,
) -> Trade:
    trade = Trade(
        id=uuid.uuid4().hex,
        kind=kind,
        status=status,
        listing_id=listing.id,
        buyer_ref=buyer_ref,
        budget_id=budget.id if budget is not None else None,
        pricing_model=listing.pricing_model,
        price_amount=listing.price_amount,
        currency=listing.currency,
        input_json=json.dumps(input_payload, ensure_ascii=False, default=str),
        created_at=now,
        updated_at=now,
    )
    session.add(trade)
    session.flush()
    try:
        append_entry(
            session,
            entry_type="hold",
            amount=listing.price_amount,
            debit=_buyer_account(buyer_ref),
            credit=_escrow_account(trade.id),
            trade_id=trade.id,
            memo=f"hold for {kind} trade on listing {listing.id}",
            now=now,
        )
    except IntegrityError as exc:  # pragma: no cover - hold_once backstop
        raise TradingError("already_held", f"trade '{trade.id}' already holds funds", 409) from exc
    return trade


def create_call(
    session: Session,
    payload: CallCreate,
    invoker: AgentInvoker,
    *,
    seed_baz: int,
    now: datetime | None = None,
    budget: Budget | None = None,
) -> TradeView:
    """Instant path: hold -> invoke seller -> settle on success / refund on failure."""
    now = now or utcnow()
    listing = _get_active_listing(session, payload.listing_id)
    if listing.pricing_model != "per_call":
        raise TradingError(
            "pricing_model_mismatch",
            f"listing '{listing.id}' is priced per_task; use the task endpoint",
            409,
        )
    _ensure_buyer_funded(
        session, payload.buyer_ref, listing.price_amount, seed_baz=seed_baz, now=now
    )
    trade = _new_trade(
        session,
        kind="call",
        status="pending",
        listing=listing,
        buyer_ref=payload.buyer_ref,
        input_payload=payload.input,
        now=now,
        budget=budget,
    )
    if budget is not None and budget_committed_baz(session, budget.id) > budget.total_limit:
        return _reject_overspent_budget(session, trade, budget, now=now)

    result = invoker.invoke_call(listing.endpoint_url, payload.input)
    trade.updated_at = now
    trade.events_json = _dump(list(result.events)) if result.events else None
    if result.ok:
        trade.status = "succeeded"
        trade.result_json = json.dumps(result.output, ensure_ascii=False, default=str)
        _settle(session, trade, memo="instant call succeeded", now=now)
    else:
        trade.status = "failed"
        trade.error = result.error
        _refund(session, trade, memo="instant call failed", now=now)
    return _trade_view(trade)


def create_task(
    session: Session,
    payload: TaskCreate,
    connector: TaskConnector,
    *,
    seed_baz: int,
    now: datetime | None = None,
    budget: Budget | None = None,
    public_url: str | None = None,
) -> TradeView:
    """Async path: hold funds, start a real A2A task at the seller, track it.

    With `public_url` set, the market also registers an A2A push-notification
    webhook for this trade (per-trade token; only its digest is stored) so the
    seller can deliver state updates without being polled.
    """
    now = now or utcnow()
    listing = _get_active_listing(session, payload.listing_id)
    if listing.pricing_model != "per_task":
        raise TradingError(
            "pricing_model_mismatch",
            f"listing '{listing.id}' is priced per_call; use the call endpoint",
            409,
        )
    _ensure_buyer_funded(
        session, payload.buyer_ref, listing.price_amount, seed_baz=seed_baz, now=now
    )
    trade = _new_trade(
        session,
        kind="task",
        status="submitted",
        listing=listing,
        buyer_ref=payload.buyer_ref,
        input_payload=payload.input,
        now=now,
        budget=budget,
    )
    if budget is not None and budget_committed_baz(session, budget.id) > budget.total_limit:
        return _reject_overspent_budget(session, trade, budget, now=now)

    push_config = None
    if public_url:
        from a2a.types import TaskPushNotificationConfig

        push_token = uuid.uuid4().hex
        trade.push_token_hash = hashlib.sha256(push_token.encode()).hexdigest()
        push_config = TaskPushNotificationConfig(
            url=f"{public_url}/a2a/push/{trade.id}", token=push_token
        )

    snapshot = connector.start_task(listing.endpoint_url, payload.input, push=push_config)
    trade.updated_at = now
    if snapshot.timed_out and trade.push_token_hash:
        # The market's request timed out but the seller task is (probably)
        # still running and a push webhook is registered: PARK in working and
        # let the terminal state arrive via push. Polling remains the manual
        # resolution path if the seller never pushes. Whatever the stream
        # yielded before the wall (typically "task:working" plus the seller
        # task id) is kept — the id is what makes cancel/poll reachable.
        trade.seller_task_id = snapshot.a2a_task_id
        trade.seller_endpoint = listing.endpoint_url
        if trade.status == "submitted":
            _transition(trade, "working")
        events = list(snapshot.events)
        events.append("a2a:timeout-parked (awaiting push)")
        trade.events_json = _dump(events)
        return _trade_view(trade)
    if snapshot.state in ("FAILED", "CANCELED", "REJECTED") or snapshot.error:
        # The task never started (or timed out with no push configured):
        # fail the trade and refund the hold.
        trade.status = "failed"
        trade.error = snapshot.error or f"seller task entered {snapshot.state}"
        _refund(session, trade, memo="seller task failed to start", now=now)
        return _trade_view(trade)

    trade.seller_task_id = snapshot.a2a_task_id
    trade.seller_endpoint = listing.endpoint_url
    if snapshot.events:
        trade.events_json = _dump(list(snapshot.events))
    if snapshot.state == "COMPLETED":
        _transition(trade, "working")
        trade.status = "completed"
        trade.result_json = _dump(snapshot.result)
        _maybe_auto_accept(session, trade, now=now)
    elif snapshot.state == "INPUT_REQUIRED" and trade.status in ("submitted", "working"):
        _transition(trade, "working")
        _transition(trade, "input_required")
    elif snapshot.state == "WORKING":
        _transition(trade, "working")
    # SUBMITTED (or any other live state): the trade stays parked as
    # "submitted" until a poll or a seller event advances it.
    return _trade_view(trade)


def _mirror_seller_state(
    session: Session,
    trade: Trade,
    state: str,
    result: object,
    *,
    error: str | None,
    now: datetime,
) -> None:
    """Mirror a seller-side A2A task state into the trade state machine.

    The single state-transition core shared by BOTH delivery channels:
    polling (`poll_task`) and A2A push notifications
    (`apply_push_notification`). No money rule lives here that does not also
    live on the other path.
    """
    trade.updated_at = now
    if state in ("COMPLETED", "FAILED", "CANCELED", "REJECTED"):
        if trade.status == "submitted":
            _transition(trade, "working")
        _transition(trade, "completed")
        if state == "COMPLETED":
            trade.result_json = _dump(result)
            _maybe_auto_accept(session, trade, now=now)
        else:
            # Seller-side failure surfaces as a deliverable the buyer can reject
            # (refund) rather than silently vanishing funds.
            trade.result_json = _dump({"seller_status": state, "detail": error})
    elif state == "INPUT_REQUIRED" and trade.status in ("submitted", "working"):
        # Mirror the seller's ask-for-input verbatim: visible to the buyer,
        # cancelable, TTL-covered. The market cannot answer it programmatically
        # (yet), so the trade parks until the seller moves on.
        if trade.status == "submitted":
            _transition(trade, "working")
        _transition(trade, "input_required")
    elif state == "WORKING" and trade.status in ("submitted", "input_required"):
        _transition(trade, "working")


def poll_task(
    session: Session,
    trade_id: str,
    connector: TaskConnector,
    *,
    now: datetime | None = None,
    ttl_seconds: int = 0,
) -> TradeView:
    """Ask the seller's A2A task for its state and mirror it into the trade."""
    now = now or utcnow()
    trade = _get_trade(session, trade_id)
    if trade.kind != "task":
        raise TradingError("not_a_task", f"trade '{trade_id}' is a {trade.kind}", 409)
    if ttl_seconds and _expire_stale(
        session, trade, now=now, ttl_seconds=ttl_seconds
    ):
        # TTL won the race: the refund must COMMIT with this response (raising
        # the terminal 409 below would roll the expiry back alongside it).
        return _trade_view(trade)
    if trade.status in ("accepted", "rejected", "canceled"):
        raise TradingError(
            "invalid_transition", f"task '{trade_id}' is already {trade.status}", 409
        )
    if not trade.seller_task_id or not trade.seller_endpoint:
        raise TradingError(
            "task_not_connected",
            f"task '{trade_id}' has no seller-side A2A task to poll",
            409,
        )

    snapshot = connector.poll_task(trade.seller_endpoint, trade.seller_task_id)
    if snapshot.timed_out:
        # Seller slow, not failed: keep waiting (push may still deliver).
        return _trade_view(trade)
    _mirror_seller_state(
        session, trade, snapshot.state, snapshot.result,
        error=snapshot.error, now=now,
    )
    return _trade_view(trade)


def apply_push_notification(
    session: Session,
    trade_id: str,
    state: str,
    result: object,
    *,
    error: str | None = None,
    now: datetime | None = None,
    ttl_seconds: int = 0,
) -> TradeView:
    """Apply an authenticated A2A push notification to its task trade.

    Token verification happens at the route (`/a2a/push/{trade_id}`); this is
    the state side — same mirror core as polling, so auto-acceptance, the
    errored-deliverable gate and all settlement discipline apply unchanged.
    """
    now = now or utcnow()
    trade = _get_trade(session, trade_id)
    if trade.kind != "task":
        raise TradingError("not_a_task", f"trade '{trade_id}' is a {trade.kind}", 409)
    if ttl_seconds and _expire_stale(
        session, trade, now=now, ttl_seconds=ttl_seconds
    ):
        # TTL won the race: drop the push (too late to deliver) and commit
        # the refund rather than answering 409 and rolling the expiry back.
        return _trade_view(trade)
    if trade.status in ("accepted", "rejected", "canceled"):
        raise TradingError(
            "invalid_transition", f"task '{trade_id}' is already {trade.status}", 409
        )
    _mirror_seller_state(session, trade, state, result, error=error, now=now)
    return _trade_view(trade)


def _dump(value: object) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, default=str)


def _transition(trade: Trade, new_status: str) -> None:
    allowed = TASK_TRANSITIONS.get(trade.status, set())
    if new_status not in allowed:
        raise TradingError(
            "invalid_transition",
            f"task '{trade.id}' cannot move {trade.status} -> {new_status}; "
            f"allowed: {sorted(allowed) if allowed else ['<terminal>']}",
            409,
        )
    trade.status = new_status


def _maybe_auto_accept(session: Session, trade: Trade, *, now: datetime) -> None:
    """Pre-authorized termination for completed tasks under an auto-accept budget.

    Runs at the exact state-machine point where a human buyer would act, through
    the same accept/reject paths — settlement discipline and the ledger's
    one-terminal-entry-per-trade gates apply unchanged. Budgets created while
    active keep auto-terminating their in-flight trades even after revocation
    (revocation stops NEW purchases only).

    Quality gate: a deliverable shaped like a FAILED result — the bazaar
    convention is `{"ok": false, "error": ...}` — is auto-REJECTED (refund)
    instead of paid for. Sellers that legitimately report negative findings
    (e.g. a validator answering "your JSON is invalid") should shape those as
    successful results, not errored ones.
    """
    if trade.kind != "task" or trade.budget_id is None or trade.status != "completed":
        return
    budget = session.get(Budget, trade.budget_id)
    if budget is None or not budget.auto_accept:
        return
    result = None
    if trade.result_json:
        try:
            result = json.loads(trade.result_json)
        except ValueError:
            result = None
    if isinstance(result, dict) and result.get("ok") is False and "error" in result:
        reject_task(
            session,
            trade.id,
            RejectRequest(
                buyer_ref=trade.buyer_ref,
                reason=f"auto-rejected under budget {budget.id}: errored deliverable",
            ),
            now=now,
        )
        return
    accept_task(
        session,
        trade.id,
        AcceptRequest(
            buyer_ref=trade.buyer_ref,
            note=f"auto-accepted under budget {budget.id}",
        ),
        now=now,
    )


def _require_buyer(trade: Trade, buyer_ref: str | None) -> None:
    if buyer_ref is not None and buyer_ref != trade.buyer_ref:
        raise TradingError(
            "wrong_buyer",
            f"trade '{trade.id}' belongs to buyer '{trade.buyer_ref}'",
            403,
        )


def accept_task(
    session: Session,
    trade_id: str,
    request: AcceptRequest,
    *,
    now: datetime | None = None,
) -> TradeView:
    """Buyer acceptance is the ONLY settle path for tasks."""
    now = now or utcnow()
    trade = _get_trade(session, trade_id)
    _require_buyer(trade, request.buyer_ref)
    if trade.kind != "task":
        raise TradingError("not_a_task", f"trade '{trade_id}' is a {trade.kind}", 409)
    _transition(trade, "accepted")
    trade.accept_note = request.note
    trade.updated_at = now
    _settle(session, trade, memo="buyer accepted delivery", now=now)
    return _trade_view(trade)


def reject_task(
    session: Session,
    trade_id: str,
    request: RejectRequest,
    *,
    now: datetime | None = None,
) -> TradeView:
    now = now or utcnow()
    trade = _get_trade(session, trade_id)
    _require_buyer(trade, request.buyer_ref)
    if trade.kind != "task":
        raise TradingError("not_a_task", f"trade '{trade_id}' is a {trade.kind}", 409)
    _transition(trade, "rejected")
    trade.reject_reason = request.reason
    trade.updated_at = now
    _refund(session, trade, memo="buyer rejected delivery", now=now)
    return _trade_view(trade)


def cancel_task(
    session: Session,
    trade_id: str,
    request: CancelRequest,
    connector: TaskConnector,
    *,
    now: datetime | None = None,
) -> TradeView:
    """Buyer's exit for a task that will never deliver: refund + capacity back.

    The interactive half of the stranded-escrow fix (the TTL expiry in
    `_expire_stale` is the automatic half). Only live trades (submitted/
    working/input_required) are cancelable — once the seller delivered,
    accept/reject is the adjudication path. The remote A2A cancel is
    BEST-EFFORT: the money state is decided here regardless of what the
    seller answers (or whether it is even reachable); its outcome is only
    recorded in the event trace.
    """
    now = now or utcnow()
    trade = _get_trade(session, trade_id)
    _require_buyer(trade, request.buyer_ref)
    if trade.kind != "task":
        raise TradingError("not_a_task", f"trade '{trade_id}' is a {trade.kind}", 409)
    # Terminal gate BEFORE the remote attempt: an already-delivered/decided
    # trade must answer 409 without bothering the seller (a dead seller would
    # otherwise stretch this 409 by the full timeout wall). `_transition`
    # below remains the machine-level backstop for the push-completion race.
    if trade.status not in ("submitted", "working", "input_required"):
        raise TradingError(
            "invalid_transition",
            f"task '{trade_id}' is already {trade.status}; only live tasks "
            "(submitted, working, input_required) are cancelable",
            409,
        )
    if trade.seller_task_id and trade.seller_endpoint:
        snapshot = connector.cancel_task(trade.seller_endpoint, trade.seller_task_id)
        if snapshot.error:
            _append_event(trade, f"a2a:cancel-failed({snapshot.error})")
        else:
            _append_event(trade, "a2a:cancel-sent")
    _transition(trade, "canceled")
    trade.reject_reason = request.reason or "buyer canceled"
    trade.updated_at = now
    _append_event(trade, "buyer:canceled")
    _refund(session, trade, memo="buyer canceled task", now=now)
    return _trade_view(trade)


def answer_task_input(
    session: Session,
    trade_id: str,
    request: TaskInputRequest,
    connector: TaskConnector,
    *,
    now: datetime | None = None,
) -> TradeView:
    """Feed the buyer's answer to a seller task parked in input_required.

    The message goes out as an A2A message bound to the existing seller task
    id; the trade eagerly leaves input_required for working and the returned
    snapshot mirrors through the standard core (COMPLETED settles via the
    usual acceptance gates, INPUT_REQUIRED parks again, a transport failure
    keeps the trade answerable — the answer never lands as a trade failure).
    """
    now = now or utcnow()
    trade = _get_trade(session, trade_id)
    _require_buyer(trade, request.buyer_ref)
    if trade.kind != "task":
        raise TradingError("not_a_task", f"trade '{trade_id}' is a {trade.kind}", 409)
    if trade.status != "input_required":
        raise TradingError(
            "invalid_transition",
            f"task '{trade_id}' is {trade.status}; only input_required tasks "
            "can be answered",
            409,
        )
    if not trade.seller_task_id or not trade.seller_endpoint:
        raise TradingError(
            "task_not_connected",
            f"task '{trade_id}' has no seller-side A2A task to answer",
            409,
        )

    snapshot = connector.resume_task(trade.seller_endpoint, trade.seller_task_id, request.input)
    trade.updated_at = now
    if snapshot.timed_out and trade.push_token_hash:
        # The answer went out but the market's wall fired first: park and let
        # the push webhook deliver whatever the seller does with the answer.
        _transition(trade, "working")
        _append_event(trade, "a2a:timeout-parked (awaiting push)")
        return _trade_view(trade)
    if snapshot.error and not snapshot.events:
        # Transport/protocol failure — the answer never reached the seller's
        # task. Stay in input_required: the buyer may retry, cancel, or let
        # the TTL net decide. Never a trade failure.
        _append_event(trade, f"a2a:answer-failed({snapshot.error})")
        return _trade_view(trade)
    _transition(trade, "working")
    _append_event(trade, "a2a:answered")
    _mirror_seller_state(
        session, trade, snapshot.state, snapshot.result,
        error=snapshot.error, now=now,
    )
    return _trade_view(trade)


def _append_event(trade: Trade, event: str) -> None:
    events = json.loads(trade.events_json) if trade.events_json else []
    events.append(event)
    trade.events_json = _dump(events)


def _expire_stale(
    session: Session, trade: Trade, *, now: datetime, ttl_seconds: int
) -> bool:
    """TTL safety net: expire task trades parked too long in submitted/
    working/input_required.

    Lazy expiry on read (wired into get/list/poll/push) — the getter side
    effect is deliberate: no scheduler thread, works under TestClient, and
    the playground's 2.5s refresh loop makes stranding visible fast. A trade
    whose `updated_at` is older than the TTL transitions to `canceled` with a
    full refund, so escrow can never strand forever even when nobody cancels
    by hand. Returns True when this call expired the trade.
    """
    if ttl_seconds <= 0 or trade.status not in ("submitted", "working", "input_required"):
        return False
    if (now - as_utc(trade.updated_at)).total_seconds() <= ttl_seconds:
        return False
    _transition(trade, "canceled")
    trade.reject_reason = "ttl:expired"
    trade.updated_at = now
    _append_event(trade, "ttl:expired")
    _refund(session, trade, memo="task expired (ttl)", now=now)
    return True


def _settle(session: Session, trade: Trade, *, memo: str, now: datetime) -> None:
    # Settlement discipline: only accepted tasks and succeeded calls may settle.
    if trade.status not in ("accepted", "succeeded"):
        raise TradingError(
            "settle_not_allowed",
            f"trade '{trade.id}' is {trade.status}; settle requires "
            "buyer acceptance (tasks) or a successful call",
            409,
        )
    listing = session.get(Listing, trade.listing_id)
    seller = _seller_account(trade.listing_id)
    try:
        append_entry(
            session,
            entry_type="settle",
            amount=trade.price_amount,
            debit=_escrow_account(trade.id),
            credit=seller,
            trade_id=trade.id,
            memo=f"{memo} (listing {listing.id if listing else trade.listing_id})",
            now=now,
        )
    except IntegrityError as exc:
        raise TradingError(
            "already_settled", f"trade '{trade.id}' is already settled", 409
        ) from exc


def _refund(session: Session, trade: Trade, *, memo: str, now: datetime) -> None:
    # Refund discipline: only rejected/canceled tasks and failed calls may refund.
    if trade.status not in ("rejected", "failed", "canceled"):
        raise TradingError(
            "refund_not_allowed",
            f"trade '{trade.id}' is {trade.status}; refund requires "
            "buyer rejection (tasks) or a failed call",
            409,
        )
    try:
        append_entry(
            session,
            entry_type="refund",
            amount=trade.price_amount,
            debit=_escrow_account(trade.id),
            credit=_buyer_account(trade.buyer_ref),
            trade_id=trade.id,
            memo=memo,
            now=now,
        )
    except IntegrityError as exc:
        raise TradingError(
            "already_refunded", f"trade '{trade.id}' is already refunded", 409
        ) from exc


def get_trade(
    session: Session, trade_id: str, *, ttl_seconds: int = 0
) -> TradeView:
    trade = _get_trade(session, trade_id)
    if ttl_seconds:
        _expire_stale(session, trade, now=utcnow(), ttl_seconds=ttl_seconds)
    return _trade_view(trade)


def list_trades(
    session: Session, *, limit: int = 200, ttl_seconds: int = 0
) -> list[TradeView]:
    trades = list(
        session.query(Trade).order_by(Trade.created_at.desc()).limit(limit)
    )
    if ttl_seconds:
        now = utcnow()
        for trade in trades:
            _expire_stale(session, trade, now=now, ttl_seconds=ttl_seconds)
    return [_trade_view(t) for t in trades]


def _trade_view(trade: Trade) -> TradeView:
    def parse(raw: str | None) -> object:
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return raw

    return TradeView(
        id=trade.id,
        kind=trade.kind,  # type: ignore[arg-type]
        status=trade.status,
        listing_id=trade.listing_id,
        buyer_ref=trade.buyer_ref,
        budget_id=trade.budget_id,
        pricing_model=trade.pricing_model,
        price_amount=trade.price_amount,
        currency=trade.currency,
        input=parse(trade.input_json),
        result=parse(trade.result_json),
        error=trade.error,
        a2a_events=parse(trade.events_json) or [],
        accept_note=trade.accept_note,
        reject_reason=trade.reject_reason,
        created_at=as_utc(trade.created_at),
        updated_at=as_utc(trade.updated_at),
    )


__all__ = [
    "TradingError",
    "accept_task",
    "answer_task_input",
    "apply_push_notification",
    "cancel_task",
    "create_call",
    "create_task",
    "get_trade",
    "list_trades",
    "poll_task",
    "reject_task",
]
