"""FastAPI application factory for the a2a-bazaar market service."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from market import __version__
from market.config import Settings, get_settings
from market.db import (
    DurableSessionMiddleware,
    SessionFactory,
    add_missing_sqlite_columns,
    create_all,
    make_engine,
    make_session_factory,
)
from market.registry.prober import EndpointProber, HttpxEndpointProber
from market.registry.routes import registry_error_handler
from market.registry.routes import router as registry_router
from market.registry.service import RegistryError
from market.trading.a2a_connector import A2AConnector
from market.trading.invoker import AgentInvoker
from market.trading.ledger import install_money_gates
from market.trading.routes import router as trading_router
from market.trading.routes import trading_error_handler
from market.trading.service import TradingError


def create_app(
    settings: Settings | None = None,
    prober: EndpointProber | None = None,
    invoker: AgentInvoker | None = None,
) -> FastAPI:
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

    engine = make_engine(settings)
    create_all(engine)  # idempotent; new nullable columns are appended in place
    add_missing_sqlite_columns(
        engine,
        "trades",
        {
            "budget_id": "VARCHAR(32)",
            "events_json": "TEXT",
            "push_token_hash": "VARCHAR(64)",
        },
    )
    add_missing_sqlite_columns(engine, "buyers", {"disabled": "BOOLEAN"})
    install_money_gates(engine)  # append-only triggers + per-trade uniqueness
    app.state.engine = engine
    app.state.settings = settings
    app.state.session = SessionFactory(make_session_factory(engine))
    # Responses imply durability: commit the request's session BEFORE the
    # response goes out (a yield-dependency commits after — too late for a
    # client that immediately acts on the 201 it just received).
    app.add_middleware(DurableSessionMiddleware, sessions=app.state.session)
    app.state.prober = prober or HttpxEndpointProber(settings.probe_timeout_seconds)
    app.state.invoker = invoker or A2AConnector(
        timeout_seconds=settings.seller_timeout_seconds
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

    app.include_router(registry_router)
    app.include_router(trading_router)
    app.add_exception_handler(RegistryError, registry_error_handler)
    app.add_exception_handler(TradingError, trading_error_handler)
    return app


app = create_app()
