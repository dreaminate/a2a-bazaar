"""Buyer identity: claimable refs, one-time tokens, guards on money operations.

The posture under test: unclaimed buyers stay key-free (demo default), a
claimed buyer must present the right Bearer token for every money-affecting
operation, budget grant tokens remain valid delegated keys, and strict mode
(MARKET_ALLOW_UNCLAIMED=false) rejects unregistered buyers outright.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from market.config import Settings
from market.main import create_app
from market.registry.prober import FakeProber
from market.trading.invoker import FakeInvoker
from tests.conftest import make_card, make_payload


def register(client: TestClient, ref: str) -> str:
    resp = client.post("/buyers", json={"ref": ref})
    assert resp.status_code == 201, resp.text
    return resp.json()["api_token"]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def list_call(client: TestClient, amount: int = 5, name: str = "counter"):
    card = make_card(name=name, supportedInterfaces=[{"url": f"http://{name}.test/"}])
    return client.post("/listings", json=make_payload(card, amount=amount)).json()


def list_task(client: TestClient, amount: int, name: str = "summarizer"):
    card = make_card(name=name, supportedInterfaces=[{"url": f"http://{name}.test/"}])
    return client.post(
        "/listings", json=make_payload(card, model="per_task", amount=amount)
    ).json()


def test_registration_returns_token_once_and_stores_hash(
    client: TestClient, app
) -> None:
    token = register(client, "alice")
    assert token.startswith("baz_")

    detail = client.get("/buyers/alice").json()
    assert detail == {
        "ref": "alice",
        "claimed": True,
        "disabled": False,
        "created_at": detail["created_at"],
    }
    assert "api_token" not in detail

    # Only the SHA-256 digest is stored, never the token itself.
    with app.state.session.open() as session:
        from market.trading.models import Buyer

        row = session.get(Buyer, "alice")
        import hashlib

        assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()

    again = client.post("/buyers", json={"ref": "alice"})
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "buyer_exists"

    stranger = client.get("/buyers/nobody").json()
    assert stranger["claimed"] is False


def test_unclaimed_buyers_stay_key_free(client: TestClient) -> None:
    listing = list_call(client)
    trade = client.post("/trades/calls", json={"listing_id": listing["id"]})
    assert trade.status_code == 201  # no Authorization header anywhere


def test_claimed_buyer_needs_token_for_every_money_operation(
    client: TestClient,
) -> None:
    listing = list_call(client)
    task_listing = list_task(client, 6)
    token = register(client, "bob")
    wrong = auth("baz_forged")

    # Trade creation: missing token, wrong token, then the real one.
    body = {"listing_id": listing["id"], "buyer_ref": "bob"}
    assert client.post("/trades/calls", json=body).status_code == 401
    denied = client.post("/trades/calls", json=body, headers=wrong)
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "buyer_auth_rejected"
    ok = client.post("/trades/calls", json=body, headers=auth(token))
    assert ok.status_code == 201

    # Minting to a claimed buyer is guarded too.
    assert client.post("/accounts", json={"ref": "bob", "amount": 10}).status_code == 401
    minted = client.post("/accounts", json={"ref": "bob", "amount": 10}, headers=auth(token))
    assert minted.status_code in (201, 409)

    # Task acceptance guards by the TRADE's owner, not by the body's buyer_ref.
    task = client.post(
        "/trades/tasks",
        json={"listing_id": task_listing["id"], "buyer_ref": "bob"},
        headers=auth(token),
    )
    assert task.status_code == 201
    trade_id = task.json()["id"]
    # Polling is a buyer operation now: claimed buyers must present the token.
    bare_poll = client.post(f"/trades/tasks/{trade_id}/poll")
    assert bare_poll.status_code == 401
    from market.trading.a2a_connector import SellerTaskSnapshot

    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(state="COMPLETED", a2a_task_id="fake-task-1", result="done")
    ]
    polled = client.post(f"/trades/tasks/{trade_id}/poll", headers=auth(token))
    assert polled.status_code == 200
    assert polled.json()["status"] == "completed"
    # A blank buyer_ref in the body does not bypass the credential check.
    assert client.post(f"/trades/tasks/{trade_id}/accept", json={}).status_code == 401
    accepted = client.post(
        f"/trades/tasks/{trade_id}/accept", json={"buyer_ref": "bob"}, headers=auth(token)
    )
    assert accepted.status_code == 200

    # Someone else's valid token is not accepted for bob.
    carol = register(client, "carol")
    listing2 = list_call(client, amount=5, name="other")
    resp = client.post(
        "/trades/calls",
        json={"listing_id": listing2["id"], "buyer_ref": "bob"},
        headers=auth(carol),
    )
    assert resp.status_code == 403


def test_budgets_guarded_but_grant_token_still_delegates(client: TestClient) -> None:
    listing = list_call(client, amount=2)
    token = register(client, "dave")

    assert client.post(
        "/budgets",
        json={"buyer_ref": "dave", "per_trade_limit": 5, "total_limit": 10},
    ).status_code == 401
    budget = client.post(
        "/budgets",
        json={"buyer_ref": "dave", "per_trade_limit": 5, "total_limit": 10},
        headers=auth(token),
    )
    assert budget.status_code == 201
    budget_id = budget.json()["id"]
    grant = budget.json()["grant_token"]

    # In-budget purchase: the GRANT token is the credential (delegation) —
    # no buyer API token required, by design.
    trade = client.post(
        f"/budgets/{budget_id}/buy",
        json={"grant_token": grant, "listing_id": listing["id"], "input": "x"},
    )
    assert trade.status_code == 201

    # Revocation guards by the budget owner.
    no_token = client.post(f"/budgets/{budget_id}/revoke", json={"buyer_ref": "dave"})
    assert no_token.status_code == 401
    revoked = client.post(
        f"/budgets/{budget_id}/revoke", json={"buyer_ref": "dave"}, headers=auth(token)
    )
    assert revoked.status_code == 200


def test_strict_mode_rejects_unregistered_buyers(tmp_path) -> None:
    settings = Settings(
        db_url=f"sqlite:///{tmp_path}/strict.db", allow_unclaimed=False
    )
    strict = create_app(settings, prober=FakeProber(reachable=True), invoker=FakeInvoker())
    with TestClient(strict) as client:
        listing = list_call(client)
        resp = client.post("/trades/calls", json={"listing_id": listing["id"]})
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "buyer_registration_required"

        token = register(client, "eve")
        ok = client.post(
            "/trades/calls",
            json={"listing_id": listing["id"], "buyer_ref": "eve"},
            headers=auth(token),
        )
        assert ok.status_code == 201


@pytest.mark.parametrize(
    "header",
    ["", "Basic abc", "Bearer ", "bearer-not-a-scheme"],
)
def test_malformed_authorization_headers_are_rejected(client: TestClient, header: str) -> None:
    listing = list_call(client)
    register(client, "frank")
    resp = client.post(
        "/trades/calls",
        json={"listing_id": listing["id"], "buyer_ref": "frank"},
        headers={"Authorization": header} if header else None,
    )
    assert resp.status_code == 401


def test_claimed_buyer_money_reads_require_token(client: TestClient) -> None:
    token = register(client, "reader")

    # Unclaimed buyers stay readable (zero-setup demos).
    assert client.get("/accounts/nobody").status_code == 200

    # A claimed buyer's balance is that buyer's business alone.
    assert client.get("/accounts/reader").status_code == 401
    assert client.get("/accounts/reader", headers=auth(token)).status_code == 200

    budget = client.post(
        "/budgets",
        json={"buyer_ref": "reader", "per_trade_limit": 5, "total_limit": 5},
        headers=auth(token),
    ).json()
    # Detail is guarded by the budget's owner...
    assert client.get(f"/budgets/{budget['id']}").status_code == 401
    assert client.get(f"/budgets/{budget['id']}", headers=auth(token)).status_code == 200

    # ...and the list hides claimed buyers' budgets from anonymous viewers.
    anon = client.get("/budgets").json()
    assert all(b["buyer_ref"] != "reader" for b in anon["items"])
    mine = client.get("/budgets", headers=auth(token)).json()
    assert any(b["id"] == budget["id"] for b in mine["items"])


def test_rotate_invalidates_the_previous_token(client: TestClient) -> None:
    listing = list_call(client)
    old = register(client, "rotator")
    body = {"listing_id": listing["id"], "buyer_ref": "rotator"}

    fresh = client.post("/buyers/rotator/rotate", headers=auth(old))
    assert fresh.status_code == 200
    new_token = fresh.json()["api_token"]

    assert client.post("/trades/calls", json=body, headers=auth(old)).status_code == 403
    assert client.post("/trades/calls", json=body, headers=auth(new_token)).status_code == 201

    # Rotating without the current token is refused.
    assert client.post("/buyers/rotator/rotate", headers=auth("baz_forged")).status_code == 403


def test_disable_locks_identity_and_delegated_grants(client: TestClient) -> None:
    listing = list_call(client, amount=2)
    token = register(client, "victim")

    budget = client.post(
        "/budgets",
        json={"buyer_ref": "victim", "per_trade_limit": 2, "total_limit": 4},
        headers=auth(token),
    ).json()
    grant = budget["grant_token"]

    disabled = client.post("/buyers/victim/disable", headers=auth(token))
    assert disabled.status_code == 200
    assert disabled.json()["disabled"] is True

    # Valid token, disabled identity: no spending, no acceptance.
    resp = client.post(
        "/trades/calls",
        json={"listing_id": listing["id"], "buyer_ref": "victim"},
        headers=auth(token),
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "buyer_disabled"

    # The delegated grant token dies with the identity...
    buy = client.post(
        f"/budgets/{budget['id']}/buy",
        json={"grant_token": grant, "listing_id": listing["id"], "input": "x"},
    )
    assert buy.status_code == 403
    assert buy.json()["error"]["code"] == "buyer_disabled"

    # ...but revocation (stop-spending) stays available to the owner.
    revoked = client.post(
        f"/budgets/{budget['id']}/revoke", json={"buyer_ref": "victim"}, headers=auth(token)
    )
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"


def test_claimed_buyer_trades_hidden_from_anonymous(client: TestClient) -> None:
    listing = list_call(client)
    token = register(client, "trader")

    trade = client.post(
        "/trades/calls",
        json={"listing_id": listing["id"], "buyer_ref": "trader"},
        headers=auth(token),
    )
    assert trade.status_code == 201
    trade_id = trade.json()["id"]

    # Unclaimed trades stay visible (zero-setup demos).
    anon = client.post("/trades/calls", json={"listing_id": listing["id"]}).json()
    feed = client.get("/trades").json()
    assert any(t["id"] == anon["id"] for t in feed["items"])
    assert all(t["buyer_ref"] != "trader" for t in feed["items"])

    # Detail: claimed owner needs the token; with it, both feed and detail.
    assert client.get(f"/trades/{trade_id}").status_code == 401
    mine = client.get("/trades", headers=auth(token)).json()
    assert any(t["id"] == trade_id for t in mine["items"])
    assert client.get(f"/trades/{trade_id}", headers=auth(token)).status_code == 200
