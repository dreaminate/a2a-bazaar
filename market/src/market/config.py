"""Runtime settings for the market service.

Kept intentionally tiny for the Phase 0 skeleton; later phases grow this
into typed configuration for the registry, trading, and ledger modules.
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
    )
