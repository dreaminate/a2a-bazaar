"""Trading happy-path flows: the full money story for calls and tasks."""

from __future__ import annotations

from fastapi.testclient import TestClient

from market.trading.a2a_connector import SellerTaskSnapshot
from tests.conftest import make_card, make_payload


def deliver(client: TestClient, trade_id: str, result) -> None:
    """Drive a task to 'completed' via one seller poll (the delivery channel)."""
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="COMPLETED", a2a_task_id="fake-task-1", result=result)
    ]
    resp = client.post(f"/trades/tasks/{trade_id}/poll")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "completed"


def list_call(client: TestClient, amount: int = 5):
    return client.post("/listings", json=make_payload(make_card(), amount=amount)).json()


def list_task(client: TestClient, name: str, amount: int):
    return client.post(
        "/listings", json=make_payload(make_card(name=name), model="per_task", amount=amount)
    ).json()


def test_instant_call_settles_to_seller(client: TestClient) -> None:
    listing = list_call(client, amount=5)
    trade = client.post(
        "/trades/calls", json={"listing_id": listing["id"], "input": {"text": "hello"}}
    )
    assert trade.status_code == 201
    body = trade.json()
    assert body["status"] == "succeeded"
    assert body["result"] == {"echo": {"text": "hello"}}
    assert body["pricing_model"] == "per_call"
    assert body["price_amount"] == 5

    # Money story: buyer auto-seeded 1000, paid 5; seller earned 5.
    assert client.get("/accounts/demo-buyer").json()["balance"] == 995
    seller = client.get(f"/listings/{listing['id']}").json()
    assert seller["id"] == listing["id"]
    ledger = client.get("/ledger").json()
    kinds = [e["entry_type"] for e in ledger["items"]]
    assert kinds == ["settle", "hold", "mint"]  # newest first
    assert client.get("/ledger/verify").json()["ok"] is True


def test_task_full_lifecycle_accept_settles(client: TestClient) -> None:
    listing = list_task(client, "summarizer", amount=8)
    trade = client.post("/trades/tasks", json={"listing_id": listing["id"], "input": "long text"})
    assert trade.status_code == 201
    trade_id = trade.json()["id"]
    assert trade.json()["status"] == "submitted"
    # Funds frozen: buyer down 8, escrow holds 8.
    assert client.get("/accounts/demo-buyer").json()["balance"] == 992

    deliver(client, trade_id, {"summary": "short"})
    assert client.get(f"/trades/{trade_id}").json()["status"] == "completed"
    assert client.get(f"/trades/{trade_id}").json()["result"] == {"summary": "short"}

    accepted = client.post(f"/trades/tasks/{trade_id}/accept", json={"note": "good"})
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "accepted"
    assert accepted.json()["accept_note"] == "good"

    # Escrow drained into the seller's listing account; integrity holds.
    ledger = client.get("/ledger").json()
    entry = next(e for e in ledger["items"] if e["entry_type"] == "settle")
    assert entry["credit"] == f"seller:listing:{listing['id']}"
    assert client.get("/ledger/verify").json()["ok"] is True
    assert client.get("/trades").json()["total"] == 1


def test_task_rejection_refunds_buyer(client: TestClient) -> None:
    listing = list_task(client, "formatter", amount=7)
    trade = client.post("/trades/tasks", json={"listing_id": listing["id"]})
    trade_id = trade.json()["id"]
    deliver(client, trade_id, "junk")
    rejected = client.post(
        f"/trades/tasks/{trade_id}/reject", json={"reason": "wrong format"}
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    assert rejected.json()["reject_reason"] == "wrong format"
    assert client.get("/accounts/demo-buyer").json()["balance"] == 1000
    assert client.get("/ledger/verify").json()["ok"] is True


def test_price_snapshot_isolated_from_later_edits(client: TestClient) -> None:
    """A trade keeps its creation-time price even if the listing re-prices."""
    listing = list_task(client, "analyzer", amount=4)
    trade = client.post("/trades/tasks", json={"listing_id": listing["id"]})
    trade_id = trade.json()["id"]

    # The seller delists and relists the same endpoint at a higher price.
    delist = client.post(
        f"/listings/{listing['id']}/delist",
        headers={"Authorization": f"Bearer {listing['seller_token']}"},
    )
    assert delist.status_code == 200
    new_listing = client.post(
        "/listings",
        json=make_payload(make_card(name="analyzer"), model="per_task", amount=40),
    ).json()

    # The open trade still settles at the snapshotted 4 BAZ.
    deliver(client, trade_id, 1)
    accepted = client.post(f"/trades/tasks/{trade_id}/accept", json={})
    assert accepted.json()["price_amount"] == 4
    entry = next(
        e for e in client.get("/ledger").json()["items"] if e["entry_type"] == "settle"
    )
    assert entry["amount"] == 4
    assert entry["credit"] == f"seller:listing:{listing['id']}"
    assert new_listing["id"] != listing["id"]
    assert client.get("/ledger/verify").json()["ok"] is True
