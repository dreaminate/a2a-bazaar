"""Shared fixtures: isolated app per test with a temp SQLite database."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from market.config import Settings
from market.main import create_app
from market.registry.prober import FakeProber
from market.trading.invoker import FakeInvoker


@pytest.fixture
def fake_prober() -> FakeProber:
    return FakeProber(reachable=True)


@pytest.fixture
def fake_invoker() -> FakeInvoker:
    return FakeInvoker()


@pytest.fixture
def app(tmp_path, fake_prober, fake_invoker):
    settings = Settings(db_url=f"sqlite:///{tmp_path}/market-test.db")
    return create_app(settings, prober=fake_prober, invoker=fake_invoker)


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def make_card(**overrides: Any) -> dict[str, Any]:
    """A minimal, valid A2A v1 AgentCard for the seller 'translator'."""
    card: dict[str, Any] = {
        "name": "translator",
        "description": "Translates text between languages",
        "version": "1.0.0",
        "supportedInterfaces": [{"url": "http://seller-1.test/"}],
        "capabilities": {},
        "skills": [
            {
                "id": "translate",
                "name": "Translate",
                "description": "English <-> Chinese translation",
                "tags": ["translation"],
            }
        ],
    }
    for key, value in overrides.items():
        if value is None:
            card.pop(key, None)
        else:
            card[key] = value
    return card


def make_payload(
    card: dict[str, Any] | None = None,
    *,
    model: str = "per_call",
    amount: int = 5,
    currency: str = "BAZ",
) -> dict[str, Any]:
    return {
        "card": card if card is not None else make_card(),
        "pricing": {"model": model, "amount": amount, "currency": currency},
    }
