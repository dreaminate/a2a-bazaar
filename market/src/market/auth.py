"""Buyer identity: claimable refs, one-time API tokens, request guarding.

The model is deliberately incremental. Out of the box every buyer ref is
*unclaimed* and the stack stays zero-setup (demos, smoke, playground all work
key-free). `POST /buyers` claims a ref: the caller receives an API token once,
only the SHA-256 digest is stored, and from then on every money-affecting
operation for that ref must present `Authorization: Bearer <token>`.

Two credential kinds coexist on purpose:
- the buyer API token is the ROOT identity (trade, accept, budget admin);
- a budget grant token is a DELEGATED spending key (in-budget purchases),
  issued by an authenticated buyer and revocable independently.

Operators who want strict mode can set `MARKET_ALLOW_UNCLAIMED=false`:
then every buyer must be registered before any money moves.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from market.timeutil import utcnow
from market.trading.models import Buyer
from market.trading.service import TradingError


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def register_buyer(
    session: Session, ref: str, *, now: datetime | None = None
) -> tuple[str, str]:
    """Claim a buyer identity; returns (ref, api_token) with the token shown once."""
    now = now or utcnow()
    if session.get(Buyer, ref) is not None:
        raise TradingError(
            "buyer_exists", f"buyer '{ref}' is already claimed", 409
        )
    token = f"baz_{uuid.uuid4().hex}"
    session.add(Buyer(ref=ref, token_hash=_hash_token(token), created_at=now))
    session.flush()
    return ref, token


def is_claimed(session: Session, ref: str) -> bool:
    return session.get(Buyer, ref) is not None


def get_buyer(session: Session, ref: str) -> Buyer | None:
    return session.get(Buyer, ref)


def require_buyer(
    session: Session,
    ref: str,
    authorization: str | None,
    *,
    allow_unclaimed: bool = True,
    allow_disabled: bool = False,
) -> None:
    """Guard one money-affecting operation for `ref`.

    - claimed buyer: the Bearer token must match the stored digest;
    - unclaimed buyer: allowed only in lenient mode (the demo default);
    - disabled buyer: refused even with a valid token, unless the caller is an
      administrative stop-spending path (budget revocation).
    """
    buyer = get_buyer(session, ref)
    if buyer is None:
        if allow_unclaimed:
            return
        raise TradingError(
            "buyer_registration_required",
            f"buyer '{ref}' is not registered; this market requires registration "
            "before any money moves (MARKET_ALLOW_UNCLAIMED=false)",
            401,
        )

    token = _bearer(authorization)
    if token is None:
        raise TradingError(
            "buyer_auth_required",
            f"buyer '{ref}' is claimed; supply 'Authorization: Bearer <token>'",
            401,
        )
    if not hmac.compare_digest(_hash_token(token), buyer.token_hash):
        raise TradingError(
            "buyer_auth_rejected",
            f"api token rejected for buyer '{ref}'",
            403,
        )
    if buyer.disabled and not allow_disabled:
        raise TradingError(
            "buyer_disabled",
            f"buyer '{ref}' is disabled; spending and acceptance are locked "
            "(budget revocation remains available)",
            403,
        )


def resolve_buyer(
    session: Session, authorization: str | None
) -> Buyer | None:
    """The Buyer behind a VALID presented token, or None (anonymous/invalid).

    Used to scope read access: a claimed buyer's money state is visible to
    that buyer alone.
    """
    token = _bearer(authorization)
    if token is None:
        return None
    digest = _hash_token(token)
    for buyer in session.query(Buyer).all():
        if hmac.compare_digest(digest, buyer.token_hash):
            return buyer
    return None


def rotate_buyer_token(session: Session, ref: str) -> str:
    """Issue a fresh one-time token (invalidates the previous one)."""
    buyer = get_buyer(session, ref)
    if buyer is None:
        raise TradingError("buyer_not_claimed", f"buyer '{ref}' is not claimed", 404)
    token = f"baz_{uuid.uuid4().hex}"
    buyer.token_hash = _hash_token(token)
    return token


def disable_buyer(session: Session, ref: str) -> None:
    """Compromise response: lock the identity AND its delegated grant tokens.

    One-way on purpose (a disabled identity should not quietly come back);
    budget revocation stays possible as the administrative stop-spending path.
    """
    buyer = get_buyer(session, ref)
    if buyer is None:
        raise TradingError("buyer_not_claimed", f"buyer '{ref}' is not claimed", 404)
    buyer.disabled = True


def _bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def buyer_view(session: Session, ref: str) -> dict:
    buyer = get_buyer(session, ref)
    return {
        "ref": ref,
        "claimed": buyer is not None,
        "disabled": bool(buyer.disabled) if buyer else False,
        "created_at": buyer.created_at if buyer else None,
    }


__all__ = [
    "disable_buyer",
    "get_buyer",
    "is_claimed",
    "register_buyer",
    "require_buyer",
    "resolve_buyer",
    "rotate_buyer_token",
    "buyer_view",
]
