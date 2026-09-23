"""FastAPI application factory for the a2a-bazaar market service."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from market import __version__
from market.config import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(
        title="a2a-bazaar market",
        version=__version__,
        description=(
            "A2A-protocol capability marketplace: list capabilities (AgentCards), "
            "discover and compare, invoke or delegate tasks, accept, and settle "
            "in mock sandbox currency (BAZ). No real payments, ever."
        ),
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/")
    def root() -> dict[str, str]:
        return {
            "service": "a2a-bazaar-market",
            "version": __version__,
            "currency": settings.currency,
            "docs": "/docs",
        }

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "a2a-bazaar-market"}

    return app


app = create_app()
