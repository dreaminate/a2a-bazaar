"""SQLAlchemy models for the AgentCard registry."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from market.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Listing(Base):
    """A capability listing: an A2A AgentCard plus bazaar pricing.

    Money columns store integer units of the mock sandbox currency (`BAZ`).
    `endpoint_url` is the primary interface URL of the card; uniqueness among
    ACTIVE listings is enforced by the service layer, not the database, so a
    delisted agent may list again.
    """

    __tablename__ = "listings"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    agent_name: Mapped[str] = mapped_column(String(200), index=True)
    endpoint_url: Mapped[str] = mapped_column(String(500), index=True)
    card_json: Mapped[str] = mapped_column(Text)
    pricing_model: Mapped[str] = mapped_column(String(20))
    price_amount: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(20), index=True, default="active")
    # Seller credential: SHA-256 digest of the one-time token issued at
    # registration. Required for seller-side write operations (delist,
    # heartbeat). Nullable only for listings created before v0.4.1.
    seller_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
