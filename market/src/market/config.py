"""Runtime settings for the market service.

Money in a2a-bazaar is permanently mock sandbox accounting (`BAZ`);
no real payment rails exist or will be wired in.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

_DEFAULT_CORS_ORIGINS: tuple[str, ...] = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)


@dataclass(frozen=True)
class Settings:
    host: str = "0.0.0.0"
    port: int = 8000
    # All money in a2a-bazaar is mock sandbox currency. Never a real balance.
    currency: str = "BAZ"
    cors_origins: tuple[str, ...] = _DEFAULT_CORS_ORIGINS
    db_url: str = "sqlite:///market.db"
    probe_timeout_seconds: float = 2.0
    heartbeat_ttl_seconds: float = 120.0
    # Per-request timeout for the market's A2A calls to sellers (message/stream
    # plus task polling). Raise it above BAZAAR_LLM_TIMEOUT_SECONDS when
    # running slow LLM-backed sellers.
    seller_timeout_seconds: float = 15.0
    # How SELLERS reach this market for A2A push notifications (the webhook
    # URL the market registers per task trade). In compose: http://market:8000.
    public_url: str = "http://127.0.0.1:8000"
    # Mock-currency seed granted to a buyer account on first use.
    seed_baz: int = 1000
    # When False, every buyer must be registered (POST /buyers) before any
    # money moves — strict mode for operators; demos rely on the lenient True.
    allow_unclaimed: bool = True
    # TTL safety net for task trades parked in submitted/working: once a trade
    # has not advanced for this many seconds, any read (get/list/poll/push)
    # expires it to 'canceled' with a full refund — escrow can never strand
    # forever, even if nobody cancels by hand. 0 disables the net.
    task_ttl_seconds: int = 300


def get_settings() -> Settings:
    """Build settings from the environment with safe defaults."""
    cors_env = os.environ.get("MARKET_CORS_ORIGINS", "")
    cors_origins = (
        tuple(o.strip() for o in cors_env.split(",") if o.strip())
        if cors_env
        else _DEFAULT_CORS_ORIGINS
    )
    return Settings(
        host=os.environ.get("MARKET_HOST", Settings.host),
        port=int(os.environ.get("MARKET_PORT", Settings.port)),
        cors_origins=cors_origins,
        db_url=os.environ.get("MARKET_DB_URL", Settings.db_url),
        probe_timeout_seconds=float(
            os.environ.get("MARKET_PROBE_TIMEOUT_SECONDS", Settings.probe_timeout_seconds),
        ),
        heartbeat_ttl_seconds=float(
            os.environ.get("MARKET_HEARTBEAT_TTL_SECONDS", Settings.heartbeat_ttl_seconds),
        ),
        seller_timeout_seconds=float(
            os.environ.get("MARKET_SELLER_TIMEOUT_SECONDS", Settings.seller_timeout_seconds),
        ),
        public_url=os.environ.get("MARKET_PUBLIC_URL", Settings.public_url).rstrip("/"),
        seed_baz=max(0, int(os.environ.get("MARKET_SEED_BAZ", Settings.seed_baz))),
        allow_unclaimed=os.environ.get("MARKET_ALLOW_UNCLAIMED", "true").lower()
        not in ("false", "0", "no"),
        task_ttl_seconds=max(
            0, int(os.environ.get("MARKET_TASK_TTL_SECONDS", Settings.task_ttl_seconds))
        ),
    )
