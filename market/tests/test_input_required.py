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


# --- answering (v0.6.2) ---------------------------------------------------------


def seed_trade_awaiting_input(client: TestClient, name: str = "answer-seller") -> dict:
    listing = seed_task_listing(client, name)
    trade = buy_task(client, listing)
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="INPUT_REQUIRED", a2a_task_id="fake-task-1")
    ]
    resp = client.post(f"/trades/tasks/{trade['id']}/poll")
    assert resp.json()["status"] == "input_required"
    return trade


def answer(client: TestClient, trade_id: str, **body) -> object:
    return client.post(f"/trades/tasks/{trade_id}/input", json=body)


def test_answer_resumes_and_delivers(client: TestClient) -> None:
    trade = seed_trade_awaiting_input(client, "answer-done")
    endpoint = "http://answer-done.test/"
    client.app.state.invoker.task_resume = SellerTaskSnapshot(
        state="COMPLETED", a2a_task_id="fake-task-1", result={"ok": True}
    )
    resp = answer(client, trade["id"], input="the missing value is 42")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "completed"
    assert body["result"] == {"ok": True}
    assert "a2a:answered" in body["a2a_events"]
    # Funds stay held until the buyer accepts the delivered work.
    assert client.app.state.invoker.resume_calls == [(endpoint, "fake-task-1")]
    assert client.get("/ledger/verify").json()["ok"] is True


def test_answer_back_to_working(client: TestClient) -> None:
    trade = seed_trade_awaiting_input(client, "answer-work")
    resp = answer(client, trade["id"], input="go on")
    assert resp.status_code == 200
    assert resp.json()["status"] == "working"


def test_seller_asks_again_after_answer(client: TestClient) -> None:
    trade = seed_trade_awaiting_input(client, "answer-again")
    client.app.state.invoker.task_resume = SellerTaskSnapshot(
        state="INPUT_REQUIRED", a2a_task_id="fake-task-1"
    )
    resp = answer(client, trade["id"], input="partial answer")
    assert resp.status_code == 200
    assert resp.json()["status"] == "input_required"


def test_answer_transport_failure_keeps_trade_answerable(client: TestClient) -> None:
    trade = seed_trade_awaiting_input(client, "answer-dead")
    client.app.state.invoker.task_resume = SellerTaskSnapshot(
        state="FAILED", a2a_task_id="fake-task-1", error="a2a error: connection refused"
    )
    resp = answer(client, trade["id"], buyer_ref="ir-buyer", input="hello?")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "input_required"  # NOT failed, NOT refunded
    assert any(
        e.startswith("a2a:answer-failed(") for e in body["a2a_events"]
    ), body["a2a_events"]
    # A retry can still land (the trade is alive and held).
    client.app.state.invoker.task_resume = SellerTaskSnapshot(
        state="WORKING", a2a_task_id="fake-task-1"
    )
    retry = answer(client, trade["id"], buyer_ref="ir-buyer", input="hello??")
    assert retry.status_code == 200
    assert retry.json()["status"] == "working"


def test_answer_timeout_parks_with_push(app, client, monkeypatch) -> None:
    from tests.test_push_notifications import make_task_with_token

    listing = seed_task_listing(client, "answer-slow")
    trade = make_task_with_token(client, monkeypatch, listing)
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="INPUT_REQUIRED", a2a_task_id="fake-task-1")
    ]
    assert client.post(f"/trades/tasks/{trade['id']}/poll").json()["status"] == (
        "input_required"
    )
    client.app.state.invoker.task_resume = SellerTaskSnapshot(
        state="WORKING",
        a2a_task_id="fake-task-1",
        timed_out=True,
        error="a2a timeout: answer sent but no seller event in time",
    )
    resp = answer(client, trade["id"], input="still here")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "working"
    assert "a2a:timeout-parked (awaiting push)" in body["a2a_events"]


def test_seller_failure_after_answer_is_rejectable(client: TestClient) -> None:
    """A genuine seller-side FAILED after the answer surfaces as a
    rejectable deliverable (refund), not as a vanished trade."""
    trade = seed_trade_awaiting_input(client, "answer-fail")
    client.app.state.invoker.task_resume = SellerTaskSnapshot(
        state="FAILED", a2a_task_id="fake-task-1"
    )
    resp = answer(client, trade["id"], input="as requested")
    assert resp.status_code == 200
    assert resp.json()["status"] == "completed"
    trade_id = trade["id"]
    reject = client.post(f"/trades/tasks/{trade_id}/reject", json={})
    assert reject.status_code == 200
    assert reject.json()["status"] == "rejected"
    assert client.get("/ledger/verify").json()["ok"] is True


def test_answer_guards(client: TestClient) -> None:
    trade = seed_trade_awaiting_input(client, "answer-guard")
    # Only input_required tasks are answerable.
    other = buy_task(client, seed_task_listing(client, "answer-guard2"), buyer="ir-buyer")
    wrong_state = answer(client, other["id"], input="too early")
    assert wrong_state.status_code == 409
    assert error_code(wrong_state) == "invalid_transition"
    # Calls are not answerable.
    call_listing = client.post(
        "/listings", json=make_payload(make_card(name="ac"), model="per_call", amount=5)
    ).json()
    call = client.post("/trades/calls", json={"listing_id": call_listing["id"]})
    assert answer(client, call.json()["id"]).status_code == 409
    assert error_code(answer(client, call.json()["id"])) == "not_a_task"
    # Wrong buyer refused.
    assert answer(client, trade["id"], buyer_ref="attacker").status_code == 403


def test_claimed_buyer_answer_requires_token(client: TestClient) -> None:
    registered = client.post("/buyers", json={"ref": "bob"})
    assert registered.status_code == 201
    token = registered.json()["api_token"]
    auth = {"Authorization": f"Bearer {token}"}
    listing = seed_task_listing(client, "answer-claimed")
    resp = client.post(
        "/trades/tasks",
        json={"listing_id": listing, "buyer_ref": "bob"},
        headers=auth,
    )
    assert resp.status_code == 201
    trade = resp.json()
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="INPUT_REQUIRED", a2a_task_id="fake-task-1")
    ]
    assert client.post(
        f"/trades/tasks/{trade['id']}/poll", headers=auth
    ).json()["status"] == "input_required"

    bare = answer(client, trade["id"], input="no token")
    assert bare.status_code == 401
    assert error_code(bare) == "buyer_auth_required"
    ok = client.post(
        f"/trades/tasks/{trade['id']}/input",
        json={"input": "with token"},
        headers=auth,
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "working"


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
