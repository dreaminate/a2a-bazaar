"""Ledger adversarial gates: append-only and terminal-uniqueness at the DB level."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

from market.trading.invoker import InvocationResult
from tests.conftest import make_card, make_payload


def _seed_call_trade(client: TestClient) -> str:
    """Register a per_call listing and run one successful instant call."""
    listing = client.post(
        "/listings", json=make_payload(make_card(), amount=5)
    ).json()
    trade = client.post(
        "/trades/calls", json={"listing_id": listing["id"], "input": "hi"}
    ).json()
    assert trade["status"] == "succeeded"
    return trade["id"]


def test_ledger_update_rejected_by_database(app, client: TestClient) -> None:
    _seed_call_trade(client)
    with pytest.raises((OperationalError, IntegrityError)):
        with app.state.engine.begin() as conn:
            conn.execute(text("UPDATE ledger_entries SET amount = 999999"))


def test_ledger_delete_rejected_by_database(app, client: TestClient) -> None:
    _seed_call_trade(client)
    with pytest.raises((OperationalError, IntegrityError)):
        with app.state.engine.begin() as conn:
            conn.execute(text("DELETE FROM ledger_entries"))


def test_double_terminal_entry_rejected_by_unique_index(app, client) -> None:
    """Plant a second terminal entry directly in the ledger: the partial unique
    index (settle OR refund, once per trade) must abort it."""
    from market.timeutil import utcnow
    from market.trading.ledger import append_entry

    trade_id = _seed_call_trade(client)
    session = app.state.session.open()
    try:
        with pytest.raises(IntegrityError):
            append_entry(
                session,
                entry_type="refund",  # settle already exists for this trade
                amount=5,
                debit=("escrow", trade_id),
                credit=("buyer", "demo-buyer"),
                trade_id=trade_id,
                memo="planted double terminal",
                now=utcnow(),
            )
        session.rollback()
    finally:
        session.close()


def test_verify_ledger_ok_after_full_flow(client: TestClient) -> None:
    _seed_call_trade(client)
    report = client.get("/ledger/verify").json()
    assert report["ok"] is True
    assert report["violations"] == []
    assert report["checked_entries"] >= 3  # mint + hold + settle


def test_ledger_feed_lists_entries_newest_first(client: TestClient) -> None:
    _seed_call_trade(client)
    feed = client.get("/ledger").json()
    seqs = [e["seq"] for e in feed["items"]]
    assert seqs == sorted(seqs, reverse=True)
    assert all(e["currency"] == "BAZ" for e in feed["items"])


def test_failed_call_refunds_and_verifies(app, client, fake_invoker) -> None:
    fake_invoker.result = InvocationResult(ok=False, error="seller exploded")
    listing = client.post("/listings", json=make_payload(make_card(), amount=5)).json()
    trade = client.post("/trades/calls", json={"listing_id": listing["id"], "input": "x"})
    assert trade.status_code == 201
    assert trade.json()["status"] == "failed"
    assert trade.json()["error"] == "seller exploded"
    # Buyer is whole again; escrow drained; ledger still verifies.
    assert client.get("/accounts/demo-buyer").json()["balance"] == 1000
    assert client.get("/ledger/verify").json()["ok"] is True
