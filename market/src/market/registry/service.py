"""Registry business rules and registration gates.

Every gate here is adversarially tested in `tests/test_registry_gates.py`:
a known-bad submission must be rejected with a stable machine-readable code.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from a2a.types import AgentCard
from google.protobuf.json_format import MessageToDict, ParseDict, ParseError
from sqlalchemy import select
from sqlalchemy.orm import Session

from market.registry.models import Listing
from market.registry.prober import EndpointProber
from market.registry.schemas import (
    ListingCreate,
    ListingView,
    PricingView,
    SkillView,
)
from market.timeutil import as_utc, utcnow

LISTING_ACTIVE = "active"
LISTING_DELISTED = "delisted"


def _hash_token(token: str) -> str:
    # Unsalted SHA-256 is fine here: seller tokens are high-entropy uuids
    # issued by the market, not user-chosen passwords.
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_seller_token(row: Listing) -> str:
    """Mint a fresh seller token for a listing and store only its digest."""
    token = f"baz_seller_{uuid.uuid4().hex}"
    row.seller_token_hash = _hash_token(token)
    return token


def verify_seller_token(row: Listing, authorization: str | None) -> bool:
    if not row.seller_token_hash:
        return False
    scheme, _, value = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return False
    return hmac.compare_digest(_hash_token(value.strip()), row.seller_token_hash)


class RegistryError(Exception):
    """Raised when a registry gate rejects the request."""

    def __init__(self, code: str, message: str, http_status: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def _parse_card(card_dict: dict[str, Any]) -> AgentCard:
    """Parse the submitted card against the A2A v1 protobuf schema.

    Unknown fields are ignored on purpose: the SDK's own agent-card endpoint
    negotiates legacy (v0.3) shapes for many HTTP clients and serves extra
    fields like `preferredTransport` — a card fetched from a real seller and
    submitted verbatim must still list cleanly.
    """
    try:
        return ParseDict(card_dict, AgentCard(), ignore_unknown_fields=True)
    except ParseError as exc:
        raise RegistryError(
            "invalid_agent_card",
            f"card does not conform to the A2A v1 AgentCard schema: {exc}",
            422,
        ) from exc


def _card_endpoint_urls(card: AgentCard) -> list[str]:
    urls = [iface.url.strip() for iface in card.supported_interfaces if iface.url.strip()]
    # Deduplicate while preserving order.
    return list(dict.fromkeys(urls))


def _require_text(value: str, field: str, code: str) -> None:
    if not value or not value.strip():
        raise RegistryError(code, f"card field '{field}' must be a non-empty string", 422)


def _validate_card_gates(card: AgentCard) -> list[str]:
    """Enforce bazaar listing rules on top of the protocol schema.

    Returns the canonical endpoint URLs on success.
    """
    _require_text(card.name, "name", "invalid_agent_card")
    _require_text(card.description, "description", "invalid_agent_card")
    _require_text(card.version, "version", "invalid_agent_card")

    if not card.HasField("capabilities"):
        raise RegistryError(
            "missing_capabilities",
            "card must declare a capabilities object",
            422,
        )

    if len(card.skills) == 0:
        raise RegistryError(
            "missing_skills",
            "card must declare at least one skill (the capability being sold)",
            422,
        )
    for skill in card.skills:
        _require_text(skill.id, "skills[].id", "invalid_skill")
        _require_text(skill.name, "skills[].name", "invalid_skill")
        _require_text(skill.description, "skills[].description", "invalid_skill")

    urls = _card_endpoint_urls(card)
    if not urls:
        raise RegistryError(
            "missing_endpoint",
            "card must declare at least one supportedInterfaces entry with an http(s) url",
            422,
        )
    for url in urls:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise RegistryError(
                "missing_endpoint",
                f"interface url '{url}' is not a valid http(s) endpoint",
                422,
            )
    return urls


def _listing_view(row: Listing, *, online: bool) -> ListingView:
    card = ParseDict(json.loads(row.card_json), AgentCard())
    skills = [
        SkillView(
            id=s.id,
            name=s.name,
            description=s.description,
            tags=list(s.tags),
        )
        for s in card.skills
    ]
    return ListingView(
        id=row.id,
        agent_name=row.agent_name,
        description=card.description,
        endpoint_url=row.endpoint_url,
        version=card.version,
        skills=skills,
        pricing=PricingView(
            model=row.pricing_model,  # type: ignore[arg-type]
            amount=row.price_amount,
            currency=row.currency,
        ),
        status=row.status,  # type: ignore[arg-type]
        online=online,
        created_at=as_utc(row.created_at),
        last_seen_at=as_utc(row.last_seen_at),
    )


def _get_listing(session: Session, listing_id: str) -> Listing:
    row = session.get(Listing, listing_id)
    if row is None:
        raise RegistryError("listing_not_found", f"no listing '{listing_id}'", 404)
    return row


def register_listing(
    session: Session,
    payload: ListingCreate,
    prober: EndpointProber,
    *,
    now: datetime | None = None,
) -> tuple[ListingView, str]:
    """Register a new listing, enforcing every admission gate in order.

    Returns (view, seller_token); the token is shown once and authorizes the
    seller-side write operations (delist, heartbeat) for this listing.
    """
    now = now or utcnow()

    card = _parse_card(payload.card)
    urls = _validate_card_gates(card)
    primary_url = urls[0]
    # A legacy (v0.3-shaped) card's TOP-LEVEL url is what A2A clients may
    # dial; if it disagrees with the interface URL the market can reach, the
    # listing would register fine but fail every call. Fail fast instead.
    legacy_url = payload.card.get("url")
    if isinstance(legacy_url, str) and legacy_url.strip() and legacy_url.strip() != primary_url:
        raise RegistryError(
            "card_url_mismatch",
            f"card declares top-level url '{legacy_url}' but interface url "
            f"'{primary_url}'; A2A clients may dial the former — start the "
            "agent with --public-url set to the address the MARKET can reach",
            422,
        )

    duplicate = session.scalar(
        select(Listing).where(
            Listing.endpoint_url == primary_url, Listing.status == LISTING_ACTIVE
        )
    )
    if duplicate is not None:
        raise RegistryError(
            "duplicate_listing",
            f"endpoint '{primary_url}' already has an active listing ('{duplicate.id}')",
            409,
        )

    if not prober.is_reachable(primary_url):
        raise RegistryError(
            "endpoint_unreachable",
            f"cannot reach agent endpoint '{primary_url}'; run the agent before listing it",
            400,
        )

    card_json = json.dumps(
        MessageToDict(card, preserving_proto_field_name=True), ensure_ascii=False
    )
    row = Listing(
        id=uuid.uuid4().hex,
        agent_name=card.name,
        endpoint_url=primary_url,
        card_json=card_json,
        pricing_model=payload.pricing.model,
        price_amount=payload.pricing.amount,
        currency=payload.pricing.currency,
        status=LISTING_ACTIVE,
        created_at=now,
        updated_at=now,
        last_seen_at=now,
    )
    session.add(row)
    session.flush()
    token = issue_seller_token(row)
    return _listing_view(row, online=True), token


def get_listing_row(session: Session, listing_id: str) -> Listing:
    """Row access for route-level seller authentication."""
    return _get_listing(session, listing_id)


def _is_online(row: Listing, now: datetime, ttl_seconds: float) -> bool:
    return (now - as_utc(row.last_seen_at)).total_seconds() <= ttl_seconds


def search_listings(
    session: Session,
    *,
    query: str = "",
    tag: str = "",
    online_only: bool = False,
    sort: str = "newest",
    now: datetime | None = None,
    ttl_seconds: float = 120.0,
) -> list[ListingView]:
    """Search ACTIVE listings by free text and tag; sort for comparison."""
    now = now or utcnow()
    rows = session.scalars(
        select(Listing).where(Listing.status == LISTING_ACTIVE)
    ).all()

    views = [_listing_view(row, online=_is_online(row, now, ttl_seconds)) for row in rows]

    q = query.strip().lower()
    if q:
        views = [
            v
            for v in views
            if q in v.agent_name.lower()
            or q in v.description.lower()
            or any(
                q in s.name.lower() or q in s.description.lower() or q in " ".join(s.tags).lower()
                for s in v.skills
            )
        ]
    if tag.strip():
        t = tag.strip().lower()
        views = [v for v in views if any(t in s_tag.lower() for s in v.skills for s_tag in s.tags)]
    if online_only:
        views = [v for v in views if v.online]

    if sort == "price_asc":
        views.sort(key=lambda v: v.pricing.amount)
    elif sort == "price_desc":
        views.sort(key=lambda v: v.pricing.amount, reverse=True)
    else:
        views.sort(key=lambda v: v.created_at, reverse=True)
    return views


def get_listing(
    session: Session,
    listing_id: str,
    *,
    now: datetime | None = None,
    ttl_seconds: float = 120.0,
) -> ListingView:
    now = now or utcnow()
    row = _get_listing(session, listing_id)
    if row.status == LISTING_DELISTED:
        raise RegistryError("listing_delisted", f"listing '{listing_id}' is delisted", 410)
    return _listing_view(row, online=_is_online(row, now, ttl_seconds))


def delist_listing(
    session: Session, listing_id: str, *, now: datetime | None = None
) -> ListingView:
    now = now or utcnow()
    row = _get_listing(session, listing_id)
    if row.status == LISTING_DELISTED:
        raise RegistryError(
            "listing_delisted", f"listing '{listing_id}' is already delisted", 409
        )
    row.status = LISTING_DELISTED
    row.updated_at = now
    session.flush()
    return _listing_view(row, online=False)


def heartbeat(
    session: Session, listing_id: str, *, now: datetime | None = None
) -> ListingView:
    now = now or utcnow()
    row = _get_listing(session, listing_id)
    if row.status == LISTING_DELISTED:
        raise RegistryError(
            "listing_delisted", f"listing '{listing_id}' is delisted; relist instead", 409
        )
    row.last_seen_at = now
    row.updated_at = now
    session.flush()
    return _listing_view(row, online=True)
