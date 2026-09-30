"""HTTP surface for the AgentCard registry."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from market.registry.prober import EndpointProber
from market.registry.schemas import (
    ListingCreate,
    ListingGrantView,
    ListingListResponse,
    ListingView,
)
from market.registry.service import (
    RegistryError,
    delist_listing,
    get_listing,
    get_listing_row,
    register_listing,
    search_listings,
    verify_seller_token,
)
from market.registry.service import heartbeat as heartbeat_listing

router = APIRouter()


def get_session(request: Request) -> Session:
    """The request's DB session, owned and committed by the durable-session
    middleware (commit lands before the response is sent)."""
    return request.state.db_session


def get_prober(request: Request) -> EndpointProber:
    return request.app.state.prober


def _error_response(exc: RegistryError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.http_status,
        content={"error": {"code": exc.code, "message": exc.message}},
    )


async def registry_error_handler(_: Request, exc: RegistryError) -> JSONResponse:
    return _error_response(exc)


@router.post("/listings", response_model=ListingGrantView, status_code=201)
def register(
    payload: ListingCreate,
    session: Session = Depends(get_session),
    prober: EndpointProber = Depends(get_prober),
) -> ListingGrantView:
    view, seller_token = register_listing(session, payload, prober)
    return ListingGrantView(**view.model_dump(), seller_token=seller_token)


def require_seller(request: Request, session: Session, listing_id: str) -> None:
    """Seller-side write operations present the listing's one-time token."""
    row = get_listing_row(session, listing_id)
    if row.seller_token_hash is None:
        raise RegistryError(
            "seller_token_missing",
            f"listing '{listing_id}' predates seller tokens and cannot be "
            "authenticated; delist it in the database and re-register",
            409,
        )
    if not verify_seller_token(row, request.headers.get("Authorization")):
        raise RegistryError(
            "seller_auth_rejected",
            f"supply 'Authorization: Bearer <seller token>' for listing '{listing_id}'",
            403,
        )


@router.get("/listings", response_model=ListingListResponse)
def search(
    request: Request,
    session: Session = Depends(get_session),
    query: str = Query("", description="Free text over agent name/description/skills"),
    tag: str = Query("", description="Tag on any skill (substring match)"),
    online: bool = Query(False, description="Only agents with a fresh heartbeat"),
    sort: str = Query("newest", pattern="^(newest|price_asc|price_desc)$"),
) -> ListingListResponse:
    ttl = request.app.state.settings.heartbeat_ttl_seconds
    views = search_listings(
        session,
        query=query,
        tag=tag,
        online_only=online,
        sort=sort,
        ttl_seconds=ttl,
    )
    return ListingListResponse(items=views, total=len(views))


@router.get("/listings/{listing_id}", response_model=ListingView)
def detail(
    request: Request,
    listing_id: str,
    session: Session = Depends(get_session),
) -> ListingView:
    ttl = request.app.state.settings.heartbeat_ttl_seconds
    return get_listing(session, listing_id, ttl_seconds=ttl)


@router.post("/listings/{listing_id}/delist", response_model=ListingView)
def delist(
    listing_id: str,
    request: Request,
    session: Session = Depends(get_session),
) -> ListingView:
    require_seller(request, session, listing_id)
    return delist_listing(session, listing_id)


@router.post("/listings/{listing_id}/heartbeat", response_model=ListingView)
def heartbeat(
    listing_id: str,
    request: Request,
    session: Session = Depends(get_session),
) -> ListingView:
    require_seller(request, session, listing_id)
    return heartbeat_listing(session, listing_id)
