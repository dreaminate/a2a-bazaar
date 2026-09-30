"""INPUT_REQUIRED mirroring: the A2A ask-for-input state, end to end.

The seller's task can legitimately park in A2A's INPUT_REQUIRED. The market
mirrors it verbatim (visible to the buyer), keeps it cancelable and
TTL-covered — but cannot answer it programmatically: there is no API to feed
the seller more input yet, so the trade sits there until the seller moves on
(a later WORKING/terminal event), the buyer cancels, or the TTL net refunds.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from market.trading.a2a_connector import SellerTaskSnapshot
from tests.conftest import make_card, make_payload
from tests.test_push_notifications import (
    KNOWN_TOKEN,
    make_task_with_token,
    push_headers,
    task_payload,
)


def seed_task_listing(client: TestClient, name: str = "asking-seller") -> str:
    listing = client.post(
        "/listings",
        json=make_payload(
            make_card(name=name, supportedInterfaces=[{"url": f"http://{name}.test/"}]),
            model="per_task",
            amount=8,
        ),
    ).json()
    return listing["id"]


def buy_task(client: TestClient, listing_id: str, buyer: str = "ir-buyer") -> dict:
    resp = client.post(
        "/trades/tasks", json={"listing_id": listing_id, "buyer_ref": buyer}
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def advance_to_working(client: TestClient, trade_id: str) -> None:
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="WORKING", a2a_task_id="fake-task-1")
    ]
    resp = client.post(f"/trades/tasks/{trade_id}/poll")
    assert resp.status_code == 200, resp.text


def error_code(resp) -> str:
    assert resp.status_code >= 400, f"unexpected success: {resp.text}"
    return resp.json()["error"]["code"]


# --- mirroring -----------------------------------------------------------------


def test_push_input_required_from_working(app, client, monkeypatch) -> None:
    listing = seed_task_listing(client)
    trade = make_task_with_token(client, monkeypatch, listing)
    working = client.post(
        f"/a2a/push/{trade['id']}",
        json=task_payload("WORKING"),
        headers=push_headers(KNOWN_TOKEN),
    )
    assert working.status_code == 200
    ask = client.post(
        f"/a2a/push/{trade['id']}",
        json=task_payload("INPUT_REQUIRED"),
        headers=push_headers(KNOWN_TOKEN),
    )
    assert ask.status_code == 200, ask.text
    assert ask.json()["status"] == "input_required"


def test_push_input_required_from_submitted(app, client, monkeypatch) -> None:
    listing = seed_task_listing(client, "early-ask")
    trade = make_task_with_token(client, monkeypatch, listing)
    ask = client.post(
        f"/a2a/push/{trade['id']}",
        json=task_payload("INPUT_REQUIRED"),
        headers=push_headers(KNOWN_TOKEN),
    )
    assert ask.status_code == 200
    assert ask.json()["status"] == "input_required"


def test_duplicate_input_required_is_idempotent(app, client, monkeypatch) -> None:
    listing = seed_task_listing(client, "dup-ask")
    trade = make_task_with_token(client, monkeypatch, listing)
    headers = push_headers(KNOWN_TOKEN)
    payload = task_payload("INPUT_REQUIRED")
    for _ in range(2):
        resp = client.post(f"/a2a/push/{trade['id']}", json=payload, headers=headers)
        assert resp.status_code == 200
    assert client.get(f"/trades/{trade['id']}").json()["status"] == "input_required"


def test_poll_mirrors_input_required(client: TestClient) -> None:
    listing = seed_task_listing(client, "poll-ask")
    trade = buy_task(client, listing)
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="INPUT_REQUIRED", a2a_task_id="fake-task-1")
    ]
    resp = client.post(f"/trades/tasks/{trade['id']}/poll")
    assert resp.status_code == 200
    assert resp.json()["status"] == "input_required"


def test_working_after_input_required_resumes(app, client, monkeypatch) -> None:
    """A seller that continues on its own unparks the trade."""
    listing = seed_task_listing(client, "resume")
    trade = make_task_with_token(client, monkeypatch, listing)
    headers = push_headers(KNOWN_TOKEN)
    assert (
        client.post(
            f"/a2a/push/{trade['id']}",
            json=task_payload("INPUT_REQUIRED"),
            headers=headers,
        ).status_code
        == 200
    )
    resume = client.post(
        f"/a2a/push/{trade['id']}",
        json=task_payload("WORKING"),
        headers=headers,
    )
    assert resume.status_code == 200
    assert resume.json()["status"] == "working"


# --- adjudication gates ----------------------------------------------------------


def test_accept_and_reject_refused_while_awaiting_input(
    client: TestClient, monkeypatch
) -> None:
    listing = seed_task_listing(client, "gates")
    trade = buy_task(client, listing)
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="INPUT_REQUIRED", a2a_task_id="fake-task-1")
    ]
    assert client.post(f"/trades/tasks/{trade['id']}/poll").json()["status"] == (
        "input_required"
    )
    accept = client.post(f"/trades/tasks/{trade['id']}/accept", json={})
    assert accept.status_code == 409
    assert error_code(accept) == "invalid_transition"
    reject = client.post(f"/trades/tasks/{trade['id']}/reject", json={})
    assert reject.status_code == 409
    assert error_code(reject) == "invalid_transition"


def test_poll_still_allowed_while_awaiting_input(client: TestClient) -> None:
    listing = seed_task_listing(client, "still-poll")
    trade = buy_task(client, listing)
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="INPUT_REQUIRED", a2a_task_id="fake-task-1")
    ]
    assert client.post(f"/trades/tasks/{trade['id']}/poll").json()["status"] == (
        "input_required"
    )
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(
            state="COMPLETED", a2a_task_id="fake-task-1", result={"ok": True}
        )
    ]
    done = client.post(f"/trades/tasks/{trade['id']}/poll")
    assert done.status_code == 200
    assert done.json()["status"] == "completed"


# --- cancel ---------------------------------------------------------------------


def test_cancel_from_input_required(app, client: TestClient) -> None:
    listing = seed_task_listing(client, "cancel-ask")
    buyer = "cancel-ir-buyer"
    client.post("/accounts", json={"ref": buyer, "amount": 100})
    trade = buy_task(client, listing, buyer=buyer)
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="INPUT_REQUIRED", a2a_task_id="fake-task-1")
    ]
    assert client.post(f"/trades/tasks/{trade['id']}/poll").json()["status"] == (
        "input_required"
    )

    resp = client.post(
        f"/trades/tasks/{trade['id']}/cancel",
        json={"buyer_ref": buyer, "reason": "not answering that"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "canceled"
    assert body["reject_reason"] == "not answering that"
    assert "a2a:cancel-sent" in body["a2a_events"]
    assert client.get(f"/accounts/{buyer}").json()["balance"] == 100
    assert client.get("/ledger/verify").json()["ok"] is True


# --- TTL -------------------------------------------------------------------------


def test_ttl_expires_input_required_trade(app, client: TestClient) -> None:
    from datetime import timedelta

    from market.timeutil import utcnow
    from market.trading.models import Trade

    listing = seed_task_listing(client, "ttl-ask")
    buyer = "ttl-ir-buyer"
    trade = buy_task(client, listing, buyer=buyer)
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="INPUT_REQUIRED", a2a_task_id="fake-task-1")
    ]
    assert client.post(f"/trades/tasks/{trade['id']}/poll").json()["status"] == (
        "input_required"
    )

    with app.state.session.open() as session:
        row = session.get(Trade, trade["id"])
        assert row is not None
        row.updated_at = utcnow() - timedelta(seconds=301)
        session.commit()

    resp = client.get(f"/trades/{trade['id']}")
    body = resp.json()
    assert body["status"] == "canceled"
    assert body["reject_reason"] == "ttl:expired"
    assert client.get(f"/accounts/{buyer}").json()["balance"] == 1000
    assert client.get("/ledger/verify").json()["ok"] is True
