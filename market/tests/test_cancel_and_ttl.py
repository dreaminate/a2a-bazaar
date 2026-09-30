"""Buyer cancel + TTL escape: the stranded-escrow fix.

Design (docs/design-buyer-cancel-and-ttl.md): a task trade parked in
submitted/working gets TWO exits — the interactive one (POST
/trades/tasks/{id}/cancel, best-effort remote A2A cancel, local refund
regardless) and the automatic one (task TTL, lazily expired on read).
Both end in the new terminal state 'canceled': escrow → buyer, budget
capacity released. No timeout ever auto-pays.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from market.config import Settings
from market.main import create_app
from market.registry.prober import FakeProber
from market.timeutil import utcnow
from market.trading.a2a_connector import SellerTaskSnapshot
from market.trading.invoker import FakeInvoker
from tests.conftest import make_card, make_payload
from tests.test_push_notifications import (
    KNOWN_TOKEN,
    make_task_with_token,
    push_headers,
    task_payload,
)

PRICE = 8


def seed_task_listing(client: TestClient, name: str = "cancel-seller") -> str:
    listing = client.post(
        "/listings",
        json=make_payload(
            make_card(name=name, supportedInterfaces=[{"url": f"http://{name}.test/"}]),
            model="per_task",
            amount=PRICE,
        ),
    ).json()
    return listing["id"]


def buy_task(
    client: TestClient,
    listing_id: str,
    buyer: str = "cancel-buyer",
    headers: dict | None = None,
) -> dict:
    resp = client.post(
        "/trades/tasks",
        json={"listing_id": listing_id, "buyer_ref": buyer},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def advance_to_working(client: TestClient, trade_id: str) -> None:
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="WORKING", a2a_task_id="fake-task-1")
    ]
    resp = client.post(f"/trades/tasks/{trade_id}/poll")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "working"


def cancel(
    client: TestClient,
    trade_id: str,
    *,
    buyer_ref: str | None = None,
    reason: str | None = None,
    headers: dict | None = None,
):
    body = {
        k: v for k, v in {"buyer_ref": buyer_ref, "reason": reason}.items() if v is not None
    }
    return client.post(
        f"/trades/tasks/{trade_id}/cancel", json=body, headers=headers
    )


def age_trade(app, trade_id: str, seconds: int) -> None:
    """Push a trade's updated_at into the past (TTL test shortcut)."""
    from market.trading.models import Trade

    with app.state.session.open() as session:
        trade = session.get(Trade, trade_id)
        assert trade is not None
        trade.updated_at = utcnow() - timedelta(seconds=seconds)
        session.commit()


def error_code(resp) -> str:
    assert resp.status_code >= 400, f"unexpected success: {resp.text}"
    return resp.json()["error"]["code"]


# --- transitions ---------------------------------------------------------------


def test_canceled_is_terminal_and_only_from_open_states() -> None:
    from market.trading.models import TASK_TRANSITIONS

    assert "canceled" in TASK_TRANSITIONS["submitted"]
    assert "canceled" in TASK_TRANSITIONS["working"]
    assert TASK_TRANSITIONS["canceled"] == set()
    for state in ("completed", "accepted", "rejected", "canceled"):
        assert "canceled" not in TASK_TRANSITIONS.get(state, set())


def test_cancel_from_submitted(app, client: TestClient) -> None:
    trade = buy_task(client, seed_task_listing(client, "sub"))
    resp = cancel(client, trade["id"], reason="taking my ball home")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "canceled"
    assert body["reject_reason"] == "taking my ball home"
    assert "buyer:canceled" in body["a2a_events"]


def test_cancel_from_working(app, client: TestClient) -> None:
    trade = buy_task(client, seed_task_listing(client, "work"))
    advance_to_working(client, trade["id"])
    resp = cancel(client, trade["id"])
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "canceled"
    assert resp.json()["reject_reason"] == "buyer canceled"


def test_cancel_completed_trade_conflict(app, client: TestClient) -> None:
    listing = seed_task_listing(client, "done")
    trade = buy_task(client, listing)
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="COMPLETED", a2a_task_id="fake-task-1", result={"n": 1})
    ]
    assert client.post(f"/trades/tasks/{trade['id']}/poll").json()["status"] == "completed"
    resp = cancel(client, trade["id"])
    assert resp.status_code == 409
    assert error_code(resp) == "invalid_transition"
    # The terminal gate precedes the remote attempt: no A2A cancel is sent
    # for a trade the buyer can no longer cancel.
    assert client.app.state.invoker.cancel_calls == []


def test_cancel_twice_conflict(app, client: TestClient) -> None:
    trade = buy_task(client, seed_task_listing(client, "twice"))
    assert cancel(client, trade["id"]).status_code == 200
    resp = cancel(client, trade["id"])
    assert resp.status_code == 409
    assert error_code(resp) == "invalid_transition"


def test_cancel_call_trade_conflict(app, client: TestClient) -> None:
    listing = client.post(
        "/listings", json=make_payload(make_card(name="cc"), model="per_call", amount=5)
    ).json()
    call = client.post("/trades/calls", json={"listing_id": listing["id"]})
    resp = cancel(client, call.json()["id"])
    assert resp.status_code == 409
    assert error_code(resp) == "not_a_task"


# --- money: refund, escrow, ledger integrity -----------------------------------


def test_cancel_refunds_buyer_and_keeps_ledger_clean(app, client: TestClient) -> None:
    listing = seed_task_listing(client, "refund")
    buyer = "refund-buyer"
    client.post("/accounts", json={"ref": buyer, "amount": 100})
    trade = buy_task(client, listing, buyer=buyer)
    assert client.get(f"/accounts/{buyer}").json()["balance"] == 100 - PRICE

    resp = cancel(client, trade["id"], buyer_ref=buyer)
    assert resp.status_code == 200
    assert client.get(f"/accounts/{buyer}").json()["balance"] == 100

    report = client.get("/ledger/verify").json()
    assert report["ok"] is True, report["violations"]
    refund = [
        e
        for e in client.get("/ledger").json()["items"]
        if e["entry_type"] == "refund" and e["trade_id"] == trade["id"]
    ]
    assert len(refund) == 1
    assert refund[0]["memo"] == "buyer canceled task"


# --- remote cancel is best-effort ----------------------------------------------


def test_remote_cancel_sent_when_task_connected(app, client: TestClient) -> None:
    listing = seed_task_listing(client, "remote")
    endpoint = "http://remote.test/"
    trade = buy_task(client, listing)
    advance_to_working(client, trade["id"])
    resp = cancel(client, trade["id"])
    assert resp.status_code == 200
    invoker: FakeInvoker = client.app.state.invoker
    assert invoker.cancel_calls == [(endpoint, "fake-task-1")]
    assert "a2a:cancel-sent" in resp.json()["a2a_events"]


def test_dead_seller_still_cancels_locally(app, client: TestClient) -> None:
    """The remote cancel raising must never block the local refund."""
    listing = seed_task_listing(client, "dead")
    buyer = "dead-buyer"
    trade = buy_task(client, listing, buyer=buyer)
    client.app.state.invoker.task_cancel = SellerTaskSnapshot(
        state="CANCELED", a2a_task_id="fake-task-1", error="a2a error: connection refused"
    )
    resp = cancel(client, trade["id"], buyer_ref=buyer)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "canceled"
    assert any(
        e.startswith("a2a:cancel-failed(") for e in body["a2a_events"]
    ), body["a2a_events"]
    assert client.get(f"/accounts/{buyer}").json()["balance"] == 1000  # seeded back


# --- guards --------------------------------------------------------------------


def test_wrong_buyer_cannot_cancel(app, client: TestClient) -> None:
    trade = buy_task(client, seed_task_listing(client, "guard"), buyer="victim")
    resp = cancel(client, trade["id"], buyer_ref="attacker")
    assert resp.status_code == 403
    assert error_code(resp) == "wrong_buyer"


def test_claimed_buyer_cancel_requires_token(app, client: TestClient) -> None:
    registered = client.post("/buyers", json={"ref": "alice"})
    assert registered.status_code == 201
    token = registered.json()["api_token"]
    auth = {"Authorization": f"Bearer {token}"}
    listing = seed_task_listing(client, "claimed")
    trade = buy_task(client, listing, buyer="alice", headers=auth)

    no_token = cancel(client, trade["id"])
    assert no_token.status_code == 401
    assert error_code(no_token) == "buyer_auth_required"

    forged = cancel(
        client, trade["id"], headers={"Authorization": "Bearer baz_forged"}
    )
    assert forged.status_code == 403

    ok = cancel(client, trade["id"], headers=auth)
    assert ok.status_code == 200
    assert ok.json()["status"] == "canceled"


# --- racing channels -----------------------------------------------------------


def test_push_after_cancel_conflict(app, client, monkeypatch) -> None:
    """A late terminal push must not resurrect (or pay for) a canceled trade."""
    listing = seed_task_listing(client, "race")
    trade = make_task_with_token(client, monkeypatch, listing, buyer="race-buyer")
    assert cancel(client, trade["id"]).status_code == 200

    resp = client.post(
        f"/a2a/push/{trade['id']}",
        json=task_payload("COMPLETED", '{"done": true}'),
        headers=push_headers(KNOWN_TOKEN),
    )
    assert resp.status_code == 409
    assert error_code(resp) == "invalid_transition"
    assert client.get(f"/trades/{trade['id']}").json()["status"] == "canceled"


def test_poll_after_cancel_is_terminal(app, client: TestClient) -> None:
    trade = buy_task(client, seed_task_listing(client, "pollguard"))
    assert cancel(client, trade["id"]).status_code == 200
    resp = client.post(f"/trades/tasks/{trade['id']}/poll")
    assert resp.status_code == 409
    assert error_code(resp) == "invalid_transition"


# --- budget capacity -----------------------------------------------------------


def test_cancel_releases_budget_capacity(app, client: TestClient) -> None:
    listing = seed_task_listing(client, "budget")
    buyer = "budget-buyer"
    grant = client.post(
        "/budgets",
        json={
            "buyer_ref": buyer,
            "per_trade_limit": PRICE,
            "total_limit": PRICE,
            "auto_accept": False,
        },
    ).json()
    trade = client.post(
        f"/budgets/{grant['id']}/buy",
        json={"grant_token": grant["grant_token"], "listing_id": listing},
    ).json()
    budget_id = grant["id"]
    assert client.get(f"/budgets/{budget_id}").json()["spent_baz"] == PRICE

    resp = cancel(client, trade["id"], buyer_ref=buyer)
    assert resp.status_code == 200
    assert client.get(f"/budgets/{budget_id}").json()["spent_baz"] == 0

    # The freed capacity funds a fresh purchase (previously it stranded).
    again = client.post(
        f"/budgets/{budget_id}/buy",
        json={"grant_token": grant["grant_token"], "listing_id": listing},
    )
    assert again.status_code == 201, again.text
    assert client.get("/ledger/verify").json()["ok"] is True


# --- TTL safety net ------------------------------------------------------------


def test_ttl_expires_on_detail_read(app, client: TestClient) -> None:
    listing = seed_task_listing(client, "ttl")
    buyer = "ttl-buyer"
    trade = buy_task(client, listing, buyer=buyer)

    age_trade(app, trade["id"], seconds=301)  # default TTL is 300
    resp = client.get(f"/trades/{trade['id']}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "canceled"
    assert body["reject_reason"] == "ttl:expired"
    assert "ttl:expired" in body["a2a_events"]
    assert client.get(f"/accounts/{buyer}").json()["balance"] == 1000
    assert client.get("/ledger/verify").json()["ok"] is True


def test_ttl_expires_on_list_read(app, client: TestClient) -> None:
    listing = seed_task_listing(client, "ttllist")
    buyer = "ttl-list-buyer"
    trade = buy_task(client, listing, buyer=buyer)
    age_trade(app, trade["id"], seconds=301)

    items = client.get("/trades").json()["items"]
    found = next(t for t in items if t["id"] == trade["id"])
    assert found["status"] == "canceled"


def test_ttl_expired_trade_poll_returns_canceled_view(app, client: TestClient) -> None:
    """Polling a stale trade must COMMIT the expiry, not 409-and-rollback."""
    trade = buy_task(client, seed_task_listing(client, "ttlpoll"), buyer="ttl-poll-buyer")
    age_trade(app, trade["id"], seconds=301)

    resp = client.post(f"/trades/tasks/{trade['id']}/poll")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "canceled"
    assert client.get(f"/trades/{trade['id']}").json()["status"] == "canceled"


def test_ttl_wins_against_late_push(app, client, monkeypatch) -> None:
    listing = seed_task_listing(client, "ttlpush")
    trade = make_task_with_token(client, monkeypatch, listing, buyer="ttl-push-buyer")
    age_trade(app, trade["id"], seconds=301)

    resp = client.post(
        f"/a2a/push/{trade['id']}",
        json=task_payload("COMPLETED", '{"done": true}'),
        headers=push_headers(KNOWN_TOKEN),
    )
    assert resp.status_code == 200  # push dropped, TTL decided
    assert resp.json()["status"] == "canceled"
    assert client.get("/ledger/verify").json()["ok"] is True


def test_ttl_leaves_fresh_trades_alone(app, client: TestClient) -> None:
    trade = buy_task(client, seed_task_listing(client, "fresh"), buyer="fresh-buyer")
    assert client.get(f"/trades/{trade['id']}").json()["status"] == "submitted"


def test_ttl_never_touches_delivered_trades(app, client: TestClient) -> None:
    listing = seed_task_listing(client, "ttldone")
    trade = buy_task(client, listing, buyer="ttl-done-buyer")
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="COMPLETED", a2a_task_id="fake-task-1", result={"n": 1})
    ]
    assert client.post(f"/trades/tasks/{trade['id']}/poll").json()["status"] == "completed"
    age_trade(app, trade["id"], seconds=301)

    assert client.get(f"/trades/{trade['id']}").json()["status"] == "completed"


@pytest.fixture
def ttl0_app(tmp_path):
    settings = Settings(
        db_url=f"sqlite:///{tmp_path}/ttl0.db",
        task_ttl_seconds=0,
    )
    return create_app(
        settings, prober=FakeProber(reachable=True), invoker=FakeInvoker()
    )


@pytest.fixture
def ttl0_client(ttl0_app) -> TestClient:
    return TestClient(ttl0_app)


def test_ttl_zero_disables_the_net(ttl0_app, ttl0_client: TestClient) -> None:
    listing = seed_task_listing(ttl0_client, "ttl0")
    trade = buy_task(ttl0_client, listing, buyer="ttl0-buyer")
    age_trade(ttl0_app, trade["id"], seconds=10_000)

    body = ttl0_client.get(f"/trades/{trade['id']}").json()
    assert body["status"] == "submitted"


def test_ttl_setting_reads_env(monkeypatch) -> None:
    from market.config import get_settings

    monkeypatch.setenv("MARKET_TASK_TTL_SECONDS", "5")
    assert get_settings().task_ttl_seconds == 5
    monkeypatch.setenv("MARKET_TASK_TTL_SECONDS", "-3")  # clamped, never negative
    assert get_settings().task_ttl_seconds == 0
