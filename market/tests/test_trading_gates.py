"""Trading adversarial gates: state machine, settlement discipline, funds."""

from __future__ import annotations

from fastapi.testclient import TestClient

from market.trading import service as trading_service
from tests.conftest import make_card, make_payload


def per_call(url: str = "http://gates-call.test/") -> dict:
    return make_payload(
        make_card(supportedInterfaces=[{"url": url}]), model="per_call", amount=5
    )


def per_task(url: str = "http://gates-task.test/") -> dict:
    return make_payload(
        make_card(supportedInterfaces=[{"url": url}]), model="per_task", amount=8
    )


def error_code(resp) -> str:
    assert resp.status_code >= 400, f"unexpected success: {resp.text}"
    return resp.json()["error"]["code"]


def seed_task_in_status(
    client: TestClient, status: str, *, pricing: dict | None = None, events: list[dict]
) -> str:
    listing = client.post("/listings", json=pricing or per_task()).json()
    trade = client.post("/trades/tasks", json={"listing_id": listing["id"], "input": "do it"})
    assert trade.status_code == 201
    trade_id = trade.json()["id"]
    for event in events:
        resp = client.post(f"/trades/tasks/{trade_id}/events", json=event)
        assert resp.status_code == 200, resp.text
    assert client.get(f"/trades/{trade_id}").json()["status"] == status
    return trade_id


def test_settle_before_acceptance_blocked(app, client: TestClient) -> None:
    """Plant: call the internal settle path on a task that is only submitted.
    The service guard must refuse (settle requires buyer acceptance)."""
    trade_id = seed_task_in_status(client, "submitted", events=[])
    session = app.state.session.open()
    try:
        from market.trading.models import Trade

        trade = session.get(Trade, trade_id)
        try:
            trading_service._settle(session, trade, memo="planted early settle", now=None)  # type: ignore[arg-type]
            raise AssertionError("early settle must be rejected")
        except trading_service.TradingError as exc:
            assert exc.code == "settle_not_allowed"
        session.rollback()
    finally:
        session.close()
    # And the buyer-facing path is equally closed before completion.
    resp = client.post(f"/trades/tasks/{trade_id}/accept", json={})
    assert resp.status_code == 409
    assert error_code(resp) == "invalid_transition"


def test_accept_twice_rejected(client: TestClient) -> None:
    trade_id = seed_task_in_status(
        client, "completed", events=[{"type": "started"}, {"type": "completed", "result": {"n": 1}}]
    )
    first = client.post(f"/trades/tasks/{trade_id}/accept", json={"note": "looks good"})
    assert first.status_code == 200
    second = client.post(f"/trades/tasks/{trade_id}/accept", json={})
    assert second.status_code == 409
    assert error_code(second) == "invalid_transition"
    assert client.get("/ledger/verify").json()["ok"] is True


def test_illegal_task_transitions_rejected(client: TestClient) -> None:
    # submitted -> completed is an illegal jump (must pass working first).
    listing = client.post("/listings", json=per_task()).json()
    trade_id = client.post(
        "/trades/tasks", json={"listing_id": listing["id"], "input": "x"}
    ).json()["id"]
    resp = client.post(f"/trades/tasks/{trade_id}/events", json={"type": "completed"})
    assert resp.status_code == 409
    assert error_code(resp) == "invalid_transition"

    # working -> working is illegal.
    client.post(f"/trades/tasks/{trade_id}/events", json={"type": "started"})
    resp = client.post(f"/trades/tasks/{trade_id}/events", json={"type": "started"})
    assert resp.status_code == 409

    # accepted is terminal: further events refused.
    client.post(f"/trades/tasks/{trade_id}/events", json={"type": "completed", "result": 1})
    client.post(f"/trades/tasks/{trade_id}/accept", json={})
    resp = client.post(f"/trades/tasks/{trade_id}/events", json={"type": "started"})
    assert resp.status_code == 409


def test_task_events_rejected_on_call_trades(client: TestClient) -> None:
    listing = client.post("/listings", json=per_call()).json()
    trade = client.post("/trades/calls", json={"listing_id": listing["id"], "input": "x"})
    assert trade.status_code == 201
    resp = client.post(f"/trades/tasks/{trade.json()['id']}/events", json={"type": "started"})
    assert resp.status_code == 409
    assert error_code(resp) == "not_a_task"


def test_insufficient_funds_rejected(client: TestClient) -> None:
    seeded = client.post("/accounts", json={"ref": "poor-buyer", "amount": 1})
    assert seeded.status_code == 201
    listing = client.post("/listings", json=per_task()).json()  # costs 8 BAZ
    resp = client.post(
        "/trades/tasks", json={"listing_id": listing["id"], "buyer_ref": "poor-buyer"}
    )
    assert resp.status_code == 422
    assert error_code(resp) == "insufficient_funds"
    # No trade row, no hold, ledger still clean.
    assert client.get("/trades").json()["total"] == 0
    assert client.get("/accounts/poor-buyer").json()["balance"] == 1
    assert client.get("/ledger/verify").json()["ok"] is True


def test_wrong_buyer_cannot_accept(client: TestClient) -> None:
    trade_id = seed_task_in_status(
        client, "completed", events=[{"type": "started"}, {"type": "completed", "result": "ok"}]
    )
    resp = client.post(f"/trades/tasks/{trade_id}/accept", json={"buyer_ref": "attacker"})
    assert resp.status_code == 403
    assert error_code(resp) == "wrong_buyer"


def test_pricing_model_mismatch_rejected(client: TestClient) -> None:
    call_listing = client.post("/listings", json=per_call()).json()
    task_listing = client.post(
        "/listings", json=per_task(url="http://gates-task2.test/")
    ).json()
    resp = client.post("/trades/tasks", json={"listing_id": call_listing["id"]})
    assert resp.status_code == 409
    assert error_code(resp) == "pricing_model_mismatch"
    resp = client.post("/trades/calls", json={"listing_id": task_listing["id"]})
    assert resp.status_code == 409


def test_trade_on_delisted_listing_rejected(client: TestClient) -> None:
    listing = client.post("/listings", json=per_call()).json()
    client.post(f"/listings/{listing['id']}/delist")
    resp = client.post("/trades/calls", json={"listing_id": listing["id"], "input": "x"})
    assert resp.status_code == 410
    assert error_code(resp) == "listing_delisted"


def test_reseed_existing_account_rejected(client: TestClient) -> None:
    client.post("/accounts", json={"ref": "rich", "amount": 50})
    resp = client.post("/accounts", json={"ref": "rich", "amount": 50})
    assert resp.status_code == 409
    assert error_code(resp) == "account_exists"
    assert client.get("/accounts/rich").json()["balance"] == 50
