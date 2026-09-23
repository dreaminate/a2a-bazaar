"""HTTP surface for the AgentCard registry."""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from market.registry.prober import EndpointProber
from market.registry.schemas import ListingCreate, ListingListResponse, ListingView
from market.registry.service import (
    RegistryError,
    delist_listing,
    get_listing,
    register_listing,
    search_listings,
)
from market.registry.service import heartbeat as heartbeat_listing

router = APIRouter()


def get_session(request: Request) -> Iterator[Session]:
    """Yield a session from the app's session factory (commit on success)."""
    yield from request.app.state.session()


def get_prober(request: Request) -> EndpointProber:
    return request.app.state.prober


def _error_response(exc: RegistryError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.http_status,
        content={"error": {"code": exc.code, "message": exc.message}},
    )


async def registry_error_handler(_: Request, exc: RegistryError) -> JSONResponse:
    return _error_response(exc)


@router.post("/listings", response_model=ListingView, status_code=201)
def register(
    payload: ListingCreate,
    session: Session = Depends(get_session),
    prober: EndpointProber = Depends(get_prober),
) -> ListingView:
    return register_listing(session, payload, prober)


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
    session: Session = Depends(get_session),
) -> ListingView:
    return delist_listing(session, listing_id)


@router.post("/listings/{listing_id}/heartbeat", response_model=ListingView)
def heartbeat(
    listing_id: str,
    session: Session = Depends(get_session),
) -> ListingView:
    return heartbeat_listing(session, listing_id)
