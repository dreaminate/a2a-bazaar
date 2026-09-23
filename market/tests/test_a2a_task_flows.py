"""A2A-connected task flows: start -> poll -> accept through the connector port."""

from __future__ import annotations

from fastapi.testclient import TestClient

from market.trading.a2a_connector import SellerTaskSnapshot
from tests.conftest import make_card, make_payload


def make_task_listing(client: TestClient, amount: int = 8) -> str:
    listing = client.post(
        "/listings",
        json=make_payload(
            make_card(supportedInterfaces=[{"url": "http://seller-t.test/"}]),
            model="per_task",
            amount=amount,
        ),
    ).json()
    return listing["id"]


def error_code(resp) -> str:
    assert resp.status_code >= 400, f"unexpected success: {resp.text}"
    return resp.json()["error"]["code"]


def test_task_started_and_polled_through_connector(client: TestClient, fake_invoker) -> None:
    listing_id = make_task_listing(client)

    fake_invoker.task_start = SellerTaskSnapshot(
        state="SUBMITTED", a2a_task_id="a2a-42"
    )
    trade = client.post("/trades/tasks", json={"listing_id": listing_id, "input": "x"})
    assert trade.status_code == 201
    trade_id = trade.json()["id"]
    assert trade.json()["status"] == "submitted"  # parked, seller acknowledged

    fake_invoker.task_polls = [
        SellerTaskSnapshot(state="WORKING", a2a_task_id="a2a-42"),
        SellerTaskSnapshot(
            state="COMPLETED", a2a_task_id="a2a-42", result={"answer": 7}
        ),
    ]
    assert client.post(f"/trades/tasks/{trade_id}/poll").json()["status"] == "working"
    done = client.post(f"/trades/tasks/{trade_id}/poll").json()
    assert done["status"] == "completed"
    assert done["result"] == {"answer": 7}

    accepted = client.post(f"/trades/tasks/{trade_id}/accept", json={})
    assert accepted.json()["status"] == "accepted"
    assert client.get("/ledger/verify").json()["ok"] is True


def test_immediately_completed_task_settles_after_accept(client: TestClient, fake_invoker) -> None:
    listing_id = make_task_listing(client, amount=5)
    fake_invoker.task_start = SellerTaskSnapshot(
        state="COMPLETED", a2a_task_id="a2a-1", result={"fast": True}
    )
    trade = client.post("/trades/tasks", json={"listing_id": listing_id}).json()
    assert trade["status"] == "completed"
    assert trade["result"] == {"fast": True}
    accepted = client.post(f"/trades/tasks/{trade['id']}/accept", json={}).json()
    assert accepted["status"] == "accepted"
    assert client.get("/ledger/verify").json()["ok"] is True


def test_task_start_failure_fails_and_refunds(client: TestClient, fake_invoker) -> None:
    listing_id = make_task_listing(client, amount=8)
    fake_invoker.task_start = SellerTaskSnapshot(
        state="FAILED", error="seller unreachable"
    )
    trade = client.post("/trades/tasks", json={"listing_id": listing_id})
    assert trade.status_code == 201
    body = trade.json()
    assert body["status"] == "failed"
    assert "seller unreachable" in body["error"]
    assert client.get("/accounts/demo-buyer").json()["balance"] == 1000
    assert client.get("/ledger/verify").json()["ok"] is True


def test_poll_guards(client: TestClient, fake_invoker) -> None:
    listing_id = make_task_listing(client)

    # Events-path task (no seller-side task handle): polling must be refused.
    fake_invoker.task_start = SellerTaskSnapshot(state="SUBMITTED")  # no a2a_task_id
    trade = client.post("/trades/tasks", json={"listing_id": listing_id}).json()
    resp = client.post(f"/trades/tasks/{trade['id']}/poll")
    assert resp.status_code == 409
    assert error_code(resp) == "task_not_connected"

    # Terminal trades refuse further polls.
    fake_invoker.task_start = SellerTaskSnapshot(
        state="COMPLETED", a2a_task_id="a2a-9", result="ok"
    )
    done = client.post("/trades/tasks", json={"listing_id": listing_id}).json()
    client.post(f"/trades/tasks/{done['id']}/accept", json={})
    resp = client.post(f"/trades/tasks/{done['id']}/poll")
    assert resp.status_code == 409
    assert error_code(resp) == "invalid_transition"


def test_poll_maps_seller_failure_to_reviewable_delivery(client: TestClient, fake_invoker) -> None:
    """A seller-side FAILED task becomes a deliverable the buyer can reject."""
    listing_id = make_task_listing(client, amount=6)
    fake_invoker.task_start = SellerTaskSnapshot(
        state="SUBMITTED", a2a_task_id="a2a-broken"
    )
    trade = client.post("/trades/tasks", json={"listing_id": listing_id}).json()
    fake_invoker.task_polls = [
        SellerTaskSnapshot(state="FAILED", a2a_task_id="a2a-broken", error="boom")
    ]
    polled = client.post(f"/trades/tasks/{trade['id']}/poll").json()
    assert polled["status"] == "completed"
    assert polled["result"]["seller_status"] == "FAILED"

    rejected = client.post(f"/trades/tasks/{trade['id']}/reject", json={"reason": "bad"})
    assert rejected.json()["status"] == "rejected"
    assert client.get("/accounts/demo-buyer").json()["balance"] == 1000
    assert client.get("/ledger/verify").json()["ok"] is True
