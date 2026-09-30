"""HTTP surface for trading, accounts, budgets, buyers, and the ledger."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from market import auth
from market.timeutil import utcnow
from market.trading import budgets as budget_service
from market.trading import service
from market.trading.invoker import AgentInvoker, TaskConnector
from market.trading.ledger import (
    account_balance,
    append_entry,
    list_entries,
    verify_ledger,
)
from market.trading.schemas import (
    AcceptRequest,
    AccountView,
    BudgetBuyRequest,
    BudgetCreate,
    BudgetGrantView,
    BudgetListResponse,
    BudgetRevokeRequest,
    BudgetView,
    BuyerCreate,
    BuyerGrantView,
    BuyerView,
    CallCreate,
    CancelRequest,
    LedgerEntryView,
    LedgerListResponse,
    RejectRequest,
    TaskCreate,
    TaskInputRequest,
    TradeListResponse,
    TradeView,
    VerifyResponse,
)
from market.trading.service import TradingError

router = APIRouter()


def get_session(request: Request) -> Session:
    """The request's DB session, owned and committed by the durable-session
    middleware (commit lands before the response is sent)."""
    return request.state.db_session


def get_invoker(request: Request) -> AgentInvoker:
    return request.app.state.invoker


def get_connector(request: Request) -> TaskConnector:
    return request.app.state.invoker


def get_seed_baz(request: Request) -> int:
    return request.app.state.settings.seed_baz


def get_task_ttl(request: Request) -> int:
    return request.app.state.settings.task_ttl_seconds


def guard_buyer(
    request: Request, session: Session, ref: str | None, *, allow_disabled: bool = False
) -> None:
    """Enforce claimed-buyer credentials for one money-affecting operation."""
    auth.require_buyer(
        session,
        ref or "",
        request.headers.get("Authorization"),
        allow_unclaimed=request.app.state.settings.allow_unclaimed,
        allow_disabled=allow_disabled,
    )


async def trading_error_handler(_: Request, exc: TradingError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.http_status,
        content={"error": {"code": exc.code, "message": exc.message}},
    )


class AccountCreate(BaseModel):
    ref: str = Field(min_length=1, max_length=100)
    amount: int = Field(gt=0)


def _account_view(session: Session, ref: str) -> AccountView:
    return AccountView(
        ref=ref,
        kind="buyer",
        balance=account_balance(session, "buyer", ref),
        currency="BAZ",
    )


@router.post("/accounts", response_model=AccountView, status_code=201)
def seed_account(
    payload: AccountCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> AccountView:
    guard_buyer(request, session, payload.ref)
    if account_balance(session, "buyer", payload.ref) > 0:
        raise TradingError(
            "account_exists", f"buyer '{payload.ref}' already holds funds", 409
        )
    append_entry(
        session,
        entry_type="mint",
        amount=payload.amount,
        debit=("issuer", "mint"),
        credit=("buyer", payload.ref),
        memo=f"explicit seed for '{payload.ref}'",
        now=utcnow(),
    )
    return _account_view(session, payload.ref)


# --- Buyer identities -----------------------------------------------------------


@router.post("/buyers", response_model=BuyerGrantView, status_code=201)
def register_buyer(
    payload: BuyerCreate, session: Session = Depends(get_session)
) -> BuyerGrantView:
    ref, api_token = auth.register_buyer(session, payload.ref)
    view = auth.buyer_view(session, ref)
    return BuyerGrantView(**view, api_token=api_token)


@router.get("/buyers/{ref}", response_model=BuyerView)
def buyer_detail(ref: str, session: Session = Depends(get_session)) -> BuyerView:
    return BuyerView(**auth.buyer_view(session, ref))


@router.post("/buyers/{ref}/rotate", response_model=BuyerGrantView)
def rotate_token(
    ref: str, request: Request, session: Session = Depends(get_session)
) -> BuyerGrantView:
    """Credential hygiene: present the current token, receive a fresh one
    (the previous token stops working immediately)."""
    guard_buyer(request, session, ref)
    token = auth.rotate_buyer_token(session, ref)
    return BuyerGrantView(**auth.buyer_view(session, ref), api_token=token)


@router.post("/buyers/{ref}/disable", response_model=BuyerView)
def disable(
    ref: str, request: Request, session: Session = Depends(get_session)
) -> BuyerView:
    """Compromise response: lock the identity and its delegated grant tokens.
    Budget revocation remains available as the stop-spending path."""
    guard_buyer(request, session, ref, allow_disabled=True)
    auth.disable_buyer(session, ref)
    return BuyerView(**auth.buyer_view(session, ref))


@router.get("/accounts/{ref}", response_model=AccountView)
def account_detail(
    ref: str,
    request: Request,
    session: Session = Depends(get_session),
) -> AccountView:
    # A claimed buyer's balance is that buyer's business alone.
    guard_buyer(request, session, ref)
    return _account_view(session, ref)


@router.post("/trades/calls", response_model=TradeView, status_code=201)
def create_call(
    payload: CallCreate,
    request: Request,
    session: Session = Depends(get_session),
    invoker: AgentInvoker = Depends(get_invoker),
    seed_baz: int = Depends(get_seed_baz),
) -> TradeView:
    guard_buyer(request, session, payload.buyer_ref)
    return service.create_call(session, payload, invoker, seed_baz=seed_baz)


@router.post("/trades/tasks", response_model=TradeView, status_code=201)
def create_task(
    payload: TaskCreate,
    request: Request,
    session: Session = Depends(get_session),
    connector: TaskConnector = Depends(get_connector),
    seed_baz: int = Depends(get_seed_baz),
) -> TradeView:
    guard_buyer(request, session, payload.buyer_ref)
    return service.create_task(
        session,
        payload,
        connector,
        seed_baz=seed_baz,
        public_url=request.app.state.settings.public_url,
    )


@router.post("/trades/tasks/{trade_id}/poll", response_model=TradeView)
def poll_task(
    trade_id: str,
    request: Request,
    session: Session = Depends(get_session),
    connector: TaskConnector = Depends(get_connector),
    task_ttl: int = Depends(get_task_ttl),
) -> TradeView:
    # Polling can drive auto-acceptance (a money move), so it belongs to the
    # buyer: claimed buyers must present their API token.
    guard_buyer(request, session, service.get_trade(session, trade_id).buyer_ref)
    return service.poll_task(session, trade_id, connector, ttl_seconds=task_ttl)


@router.post("/trades/tasks/{trade_id}/accept", response_model=TradeView)
def accept(
    trade_id: str,
    payload: AcceptRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> TradeView:
    guard_buyer(request, session, service.get_trade(session, trade_id).buyer_ref)
    return service.accept_task(session, trade_id, payload)


@router.post("/trades/tasks/{trade_id}/reject", response_model=TradeView)
def reject(
    trade_id: str,
    payload: RejectRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> TradeView:
    guard_buyer(request, session, service.get_trade(session, trade_id).buyer_ref)
    return service.reject_task(session, trade_id, payload)


@router.post("/trades/tasks/{trade_id}/cancel", response_model=TradeView)
def cancel(
    trade_id: str,
    payload: CancelRequest,
    request: Request,
    session: Session = Depends(get_session),
    connector: TaskConnector = Depends(get_connector),
) -> TradeView:
    """Buyer's escape hatch for a stuck task trade: refund, capacity back.

    Allowed from any live state (submitted/working/input_required — delivery
    has not happened). The remote A2A cancel at the seller is best-effort —
    money state is decided by the market regardless of the seller's fate.
    """
    guard_buyer(request, session, service.get_trade(session, trade_id).buyer_ref)
    return service.cancel_task(session, trade_id, payload, connector)


@router.post("/trades/tasks/{trade_id}/input", response_model=TradeView)
def answer_input(
    trade_id: str,
    payload: TaskInputRequest,
    request: Request,
    session: Session = Depends(get_session),
    connector: TaskConnector = Depends(get_connector),
) -> TradeView:
    """Answer a seller task parked in input_required.

    The buyer's input goes to the seller as an A2A message bound to the
    existing task; the trade resumes through the standard mirror core.
    """
    guard_buyer(request, session, service.get_trade(session, trade_id).buyer_ref)
    return service.answer_task_input(session, trade_id, payload, connector)


@router.get("/trades", response_model=TradeListResponse)
def list_trades(
    request: Request,
    session: Session = Depends(get_session),
    limit: int = Query(200, ge=1, le=1000),
    task_ttl: int = Depends(get_task_ttl),
) -> TradeListResponse:
    """Browse trades. Trades of CLAIMED buyers are visible only to those
    buyers (present a valid token); anonymous viewers see unclaimed ones."""
    viewer = auth.resolve_buyer(session, request.headers.get("Authorization"))
    viewer_ref = viewer.ref if viewer is not None else None
    views = [
        v
        for v in service.list_trades(session, limit=limit, ttl_seconds=task_ttl)
        if viewer_ref == v.buyer_ref or not auth.is_claimed(session, v.buyer_ref)
    ]
    return TradeListResponse(items=views, total=len(views))


@router.get("/trades/{trade_id}", response_model=TradeView)
def trade_detail(
    trade_id: str,
    request: Request,
    session: Session = Depends(get_session),
    task_ttl: int = Depends(get_task_ttl),
) -> TradeView:
    guard_buyer(request, session, service.get_trade(session, trade_id).buyer_ref)
    return service.get_trade(session, trade_id, ttl_seconds=task_ttl)


# --- Pre-authorized budgets ---------------------------------------------------


@router.post("/budgets", response_model=BudgetGrantView, status_code=201)
def create_budget(
    payload: BudgetCreate,
    request: Request,
    session: Session = Depends(get_session),
) -> BudgetGrantView:
    guard_buyer(request, session, payload.buyer_ref)
    view, grant_token = budget_service.create_budget(session, payload)
    return BudgetGrantView(**view.model_dump(), grant_token=grant_token)


@router.get("/budgets", response_model=BudgetListResponse)
def list_budgets(
    request: Request,
    session: Session = Depends(get_session),
    limit: int = Query(100, ge=1, le=500),
) -> BudgetListResponse:
    """Browse budgets. Budgets of CLAIMED buyers are visible only to those
    buyers (present a valid token); anonymous viewers see unclaimed ones."""
    viewer = auth.resolve_buyer(session, request.headers.get("Authorization"))
    viewer_ref = viewer.ref if viewer is not None else None
    views = [
        v
        for v in budget_service.list_budgets(session, limit=limit)
        if not auth.is_claimed(session, v.buyer_ref) or viewer_ref == v.buyer_ref
    ]
    return BudgetListResponse(items=views, total=len(views))


@router.get("/budgets/{budget_id}", response_model=BudgetView)
def budget_detail(
    budget_id: str,
    request: Request,
    session: Session = Depends(get_session),
) -> BudgetView:
    guard_buyer(request, session, budget_service.get_budget(session, budget_id).buyer_ref)
    return budget_service.get_budget(session, budget_id)


@router.post("/budgets/{budget_id}/revoke", response_model=BudgetView)
def revoke_budget(
    budget_id: str,
    payload: BudgetRevokeRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> BudgetView:
    # The budget's owner is the identity that must present credentials. A
    # DISABLED owner may still revoke — revocation only stops spending.
    guard_buyer(
        request,
        session,
        budget_service.get_budget(session, budget_id).buyer_ref,
        allow_disabled=True,
    )
    return budget_service.revoke_budget(session, budget_id, payload.buyer_ref)


@router.post("/budgets/{budget_id}/buy", response_model=TradeView, status_code=201)
def buy_within_budget(
    budget_id: str,
    payload: BudgetBuyRequest,
    request: Request,
    session: Session = Depends(get_session),
    invoker: AgentInvoker = Depends(get_invoker),
    connector: TaskConnector = Depends(get_connector),
    seed_baz: int = Depends(get_seed_baz),
) -> TradeView:
    return budget_service.buy_within_budget(
        session,
        budget_id,
        payload,
        invoker,
        connector,
        seed_baz=seed_baz,
        public_url=request.app.state.settings.public_url,
    )


@router.post("/a2a/push/{trade_id}", response_model=TradeView)
async def a2a_push(
    trade_id: str,
    request: Request,
    session: Session = Depends(get_session),
    task_ttl: int = Depends(get_task_ttl),
) -> TradeView:
    """A2A push-notification webhook: sellers POST task updates here.

    Authenticated by the PER-TRADE token the market issued when the task was
    created (SendMessageConfiguration.task_push_notification_config); the
    seller presents it in the X-A2A-Notification-Token header. Same mirror
    core as polling — auto-acceptance and settlement gates apply unchanged.
    """
    import hashlib
    import hmac as hmac_mod

    from market.trading.models import Trade as TradeModel

    trade = session.get(TradeModel, trade_id)
    if trade is None:
        raise TradingError("trade_not_found", f"no trade '{trade_id}'", 404)
    token = request.headers.get("X-A2A-Notification-Token")
    if not token:
        raise TradingError(
            "push_token_required",
            "supply the per-trade token in 'X-A2A-Notification-Token'",
            401,
        )
    if not trade.push_token_hash or not hmac_mod.compare_digest(
        hashlib.sha256(token.encode()).hexdigest(), trade.push_token_hash
    ):
        raise TradingError("push_token_rejected", "push token rejected", 403)

    try:
        body = await request.json()
    except ValueError:
        body = {}
    state, result, seller_task_id = _extract_push(body)
    if seller_task_id and not trade.seller_task_id:
        # A parked trade (request timed out before the task id arrived) can
        # poll again once any push reveals the seller-side id.
        trade.seller_task_id = seller_task_id
        session.flush()
    if state is None:  # artifact-only update: nothing to mirror yet
        return service.get_trade(session, trade_id, ttl_seconds=task_ttl)
    return service.apply_push_notification(
        session, trade_id, state, result, ttl_seconds=task_ttl
    )


def _normalize_a2a_state(raw: Any) -> str | None:
    """Protobuf-JSON enums arrive as full names ('TASK_STATE_COMPLETED');
    tolerate the bare name too. Returns 'COMPLETED'-style or None."""
    if not isinstance(raw, str) or not raw:
        return None
    return raw.upper().removeprefix("TASK_STATE_") or None


def _extract_push(body: Any) -> tuple[str | None, Any, str | None]:
    """Extract (state, result, seller_task_id) from a push payload.

    The body is the JSON of a StreamResponse oneof: task / statusUpdate /
    artifactUpdate (protobuf JSON, camelCase, enum names like
    TASK_STATE_COMPLETED). Artifact updates carry no new state — the result
    arrives with the terminal task/status event. The seller-side task id is
    returned whenever present (used to un-park trades that lost it).
    """
    if not isinstance(body, dict):
        return None, None, None
    if isinstance(body.get("task"), dict):
        task = body["task"]
        status = task.get("status") or {}
        state = _normalize_a2a_state(status.get("state"))
        if not state:
            return None, None, task.get("id")
        result = None
        artifacts = task.get("artifacts") or []
        texts = [
            p.get("text")
            for artifact in artifacts
            for p in artifact.get("parts", [])
            if isinstance(p, dict) and p.get("text")
        ]
        if texts:
            import json as json_mod

            try:
                result = (
                    json_mod.loads(texts[0])
                    if len(texts) == 1
                    else [json_mod.loads(t) for t in texts]
                )
            except ValueError:
                result = texts[0] if len(texts) == 1 else texts
        return state, result, task.get("id")
    if isinstance(body.get("statusUpdate"), dict):
        update = body["statusUpdate"]
        status = update.get("status") or {}
        return _normalize_a2a_state(status.get("state")), None, update.get("taskId")
    return None, None, None



@router.get("/ledger", response_model=LedgerListResponse)
def ledger(
    session: Session = Depends(get_session),
    limit: int = Query(200, ge=1, le=1000),
) -> LedgerListResponse:
    entries = list_entries(session, limit=limit)
    items = [
        LedgerEntryView(
            seq=e.seq,
            id=e.id,
            entry_type=e.entry_type,
            currency=e.currency,
            amount=e.amount,
            trade_id=e.trade_id,
            debit=f"{e.debit_kind}:{e.debit_ref}",
            credit=f"{e.credit_kind}:{e.credit_ref}",
            memo=e.memo,
            created_at=e.created_at,
        )
        for e in entries
    ]
    return LedgerListResponse(items=items, total=len(items))


@router.get("/ledger/verify", response_model=VerifyResponse)
def ledger_verify(session: Session = Depends(get_session)) -> VerifyResponse:
    report = verify_ledger(session)
    return VerifyResponse(**report.as_dict())
