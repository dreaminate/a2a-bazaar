"""Pre-authorized budgets: the autonomous-purchasing money story.

Each adversarial angle is covered: token gating, scope, per-trade and total
limits, revocation, refunds restoring capacity, and auto-acceptance settling
through the SAME ledger gates as a human buyer's acceptance.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from market.trading.invoker import InvocationResult
from tests.conftest import make_card, make_payload

BUYER = "auto-buyer"


def list_call(client: TestClient, amount: int = 5, name: str = "counter"):
    card = make_card(name=name, supportedInterfaces=[{"url": f"http://{name}.test/"}])
    return client.post("/listings", json=make_payload(card, amount=amount)).json()


def list_task(client: TestClient, amount: int, name: str = "summarizer"):
    return client.post(
        "/listings", json=make_payload(make_card(name=name), model="per_task", amount=amount)
    ).json()


def make_budget(
    client: TestClient,
    *,
    listing_id: str | None,
    per_trade: int,
    total: int,
    auto_accept: bool = True,
    buyer: str = BUYER,
):
    resp = client.post(
        "/budgets",
        json={
            "buyer_ref": buyer,
            "listing_id": listing_id,
            "per_trade_limit": per_trade,
            "total_limit": total,
            "auto_accept": auto_accept,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def buy(client: TestClient, budget_id: str, token: str, listing_id: str | None = None):
    return client.post(
        f"/budgets/{budget_id}/buy",
        json={"grant_token": token, "listing_id": listing_id, "input": "budget text"},
    )


def test_budget_call_purchase_settles_and_tracks_spend(client: TestClient) -> None:
    listing = list_call(client, amount=5)
    budget = make_budget(
        client, listing_id=listing["id"], per_trade=6, total=20
    )
    assert budget["grant_token"]
    assert budget["spent_baz"] == 0 and budget["remaining_baz"] == 20

    trade = buy(client, budget["id"], budget["grant_token"])
    assert trade.status_code == 201, trade.text
    body = trade.json()
    assert body["status"] == "succeeded"
    assert body["buyer_ref"] == BUYER
    assert body["budget_id"] == budget["id"]

    detail = client.get(f"/budgets/{budget['id']}").json()
    assert detail["spent_baz"] == 5
    assert detail["remaining_baz"] == 15
    # The grant token never appears outside the creation response.
    assert "grant_token" not in detail
    assert client.get("/ledger/verify").json()["ok"] is True


def test_budget_task_auto_accepts_on_completion(client: TestClient) -> None:
    listing = list_task(client, amount=6)
    budget = make_budget(
        client, listing_id=listing["id"], per_trade=6, total=12, auto_accept=True
    )

    trade = buy(client, budget["id"], budget["grant_token"])
    assert trade.status_code == 201
    trade_id = trade.json()["id"]
    assert trade.json()["status"] == "submitted"

    # FakeInvoker task flow: the first poll completes the task, and the
    # auto-accept policy settles it within the same request.
    polled = client.post(f"/trades/tasks/{trade_id}/poll")
    assert polled.status_code == 200
    final = polled.json()
    assert final["status"] == "accepted"
    assert "auto-accepted under budget" in final["accept_note"]
    assert client.get("/ledger/verify").json()["ok"] is True


def test_budget_auto_accept_disabled_waits_for_human(client: TestClient) -> None:
    listing = list_task(client, amount=6)
    budget = make_budget(
        client, listing_id=listing["id"], per_trade=6, total=6, auto_accept=False
    )
    trade = buy(client, budget["id"], budget["grant_token"])
    trade_id = trade.json()["id"]
    for _ in range(5):
        if client.get(f"/trades/{trade_id}").json()["status"] == "completed":
            break
        client.post(f"/trades/tasks/{trade_id}/poll")
    assert client.get(f"/trades/{trade_id}").json()["status"] == "completed"

    accepted = client.post(f"/trades/tasks/{trade_id}/accept", json={"buyer_ref": BUYER})
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "accepted"


def test_budget_per_trade_limit_rejects_expensive_listing(client: TestClient) -> None:
    listing = list_call(client, amount=9)
    budget = make_budget(client, listing_id=listing["id"], per_trade=6, total=50)
    resp = buy(client, budget["id"], budget["grant_token"])
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "budget_per_trade_exceeded"
    # No trade, no hold.
    assert client.get("/trades").json()["total"] == 0
    assert client.get("/budgets").json()["items"][0]["spent_baz"] == 0


def test_budget_total_limit_exhausts_and_refunds_restore_capacity(
    client: TestClient,
) -> None:
    listing = list_call(client, amount=4)
    budget = make_budget(client, listing_id=listing["id"], per_trade=4, total=12)

    for _ in range(3):
        assert buy(client, budget["id"], budget["grant_token"]).status_code == 201
    assert client.get(f"/budgets/{budget['id']}").json()["remaining_baz"] == 0

    fourth = buy(client, budget["id"], budget["grant_token"])
    assert fourth.status_code == 422
    assert fourth.json()["error"]["code"] == "budget_exhausted"

    # A refunded trade (failed call) hands capacity back to the budget: the
    # capacity check passes up front, the call then fails, the hold refunds.
    fresh = make_budget(client, listing_id=listing["id"], per_trade=4, total=4)
    client.app.state.invoker.result = InvocationResult(ok=False, error="seller exploded")
    failed = buy(client, fresh["id"], fresh["grant_token"])
    assert failed.status_code == 201
    assert failed.json()["status"] == "failed"
    detail = client.get(f"/budgets/{fresh['id']}").json()
    assert detail["spent_baz"] == 0 and detail["remaining_baz"] == 4

    # And the freed budget can now afford another call.
    client.app.state.invoker.result = None
    retry = buy(client, fresh["id"], fresh["grant_token"])
    assert retry.status_code == 201
    assert retry.json()["status"] == "succeeded"
    assert client.get("/ledger/verify").json()["ok"] is True


def test_budget_wrong_token_is_rejected(client: TestClient) -> None:
    listing = list_call(client, amount=2)
    budget = make_budget(client, listing_id=listing["id"], per_trade=2, total=10)
    resp = buy(client, budget["id"], "forged-token")
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "budget_grant_rejected"
    assert client.get("/trades").json()["total"] == 0


def test_budget_revocation_blocks_new_purchases(client: TestClient) -> None:
    listing = list_call(client, amount=2)
    budget = make_budget(client, listing_id=listing["id"], per_trade=2, total=10)
    assert buy(client, budget["id"], budget["grant_token"]).status_code == 201

    revoked = client.post(f"/budgets/{budget['id']}/revoke", json={"buyer_ref": BUYER})
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"
    assert revoked.json()["revoked_at"] is not None

    again = buy(client, budget["id"], budget["grant_token"])
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "budget_revoked"
    # Double revoke is an error, and only the owner may revoke.
    again = client.post(f"/budgets/{budget['id']}/revoke", json={"buyer_ref": BUYER})
    assert again.status_code == 409
    intruder = client.post(
        f"/budgets/{budget['id']}/revoke", json={"buyer_ref": "intruder"}
    )
    assert intruder.status_code == 403


def test_budget_scope_and_unscoped_requirements(client: TestClient) -> None:
    allowed = list_call(client, amount=2, name="allowed")
    other = list_call(client, amount=2, name="other")

    scoped = make_budget(client, listing_id=allowed["id"], per_trade=5, total=10)
    assert (
        buy(client, scoped["id"], scoped["grant_token"], listing_id=other["id"]).status_code
        == 409
    )
    assert (
        buy(client, scoped["id"], scoped["grant_token"], listing_id=allowed["id"]).status_code
        == 201
    )

    # Unscoped budget: the agent must say which listing it is buying from.
    roaming = make_budget(client, listing_id=None, per_trade=5, total=10)
    assert buy(client, roaming["id"], roaming["grant_token"]).status_code == 422
    assert (
        buy(client, roaming["id"], roaming["grant_token"], listing_id=other["id"]).status_code
        == 201
    )


def test_budget_validation_gates(client: TestClient) -> None:
    # Unknown listing scope.
    resp = client.post(
        "/budgets",
        json={"buyer_ref": BUYER, "listing_id": "nope", "per_trade_limit": 5, "total_limit": 10},
    )
    assert resp.status_code == 404

    # total < per_trade is a configuration mistake.
    resp = client.post(
        "/budgets", json={"buyer_ref": BUYER, "per_trade_limit": 10, "total_limit": 5}
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_limits"


def test_budget_listing_view_lists_budgets(client: TestClient) -> None:
    listing = list_call(client, amount=3)
    make_budget(client, listing_id=listing["id"], per_trade=3, total=9)
    make_budget(client, listing_id=None, per_trade=3, total=9, buyer="other-buyer")

    feed = client.get("/budgets").json()
    assert feed["total"] == 2
    assert {b["buyer_ref"] for b in feed["items"]} == {BUYER, "other-buyer"}


def test_errored_deliverable_is_auto_rejected_not_paid(client: TestClient) -> None:
    """The bazaar convention: {"ok": false, "error": ...} means FAILED work.
    A pre-authorized auto-accept must not pay for it — the market auto-rejects
    and refunds instead."""
    listing = list_task(client, amount=6)
    budget = make_budget(
        client, listing_id=listing["id"], per_trade=6, total=6, auto_accept=True
    )
    trade = buy(client, budget["id"], budget["grant_token"])
    trade_id = trade.json()["id"]

    from market.trading.a2a_connector import SellerTaskSnapshot

    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(
            state="COMPLETED",
            a2a_task_id="fake-task-1",
            result={"ok": False, "error": "llm call failed: boom"},
        )
    ]
    polled = client.post(f"/trades/tasks/{trade_id}/poll")
    assert polled.status_code == 200
    body = polled.json()
    assert body["status"] == "rejected"
    assert "auto-rejected" in body["reject_reason"]
    # Refunded: buyer whole again, budget capacity restored.
    assert client.get(f"/accounts/{BUYER}").json()["balance"] == 1000
    detail = client.get(f"/budgets/{budget['id']}").json()
    assert detail["spent_baz"] == 0 and detail["remaining_baz"] == 6
    assert client.get("/ledger/verify").json()["ok"] is True


def test_negative_finding_still_pays_under_auto_accept(client: TestClient) -> None:
    """A legitimate negative answer (validator says 'invalid JSON') is shaped
    without the error convention and IS a payable deliverable."""
    listing = list_task(client, amount=4)
    budget = make_budget(
        client, listing_id=listing["id"], per_trade=4, total=4, auto_accept=True
    )
    trade = buy(client, budget["id"], budget["grant_token"])
    trade_id = trade.json()["id"]

    from market.trading.a2a_connector import SellerTaskSnapshot

    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(
            state="COMPLETED",
            a2a_task_id="fake-task-1",
            result={"ok": False, "verdict": "invalid_json", "detail": "line 1"},
        )
    ]
    polled = client.post(f"/trades/tasks/{trade_id}/poll")
    assert polled.json()["status"] == "accepted"  # no "error" key -> not failed work
    assert client.get("/ledger/verify").json()["ok"] is True


def test_concurrent_overspend_is_caught_after_the_hold(app, client: TestClient) -> None:
    """Race close: two purchases pass the advisory pre-check; the one whose
    hold tips committed BAZ over total_limit is failed and refunded at commit
    time. We simulate the race by calling the trade-creation service directly
    (no pre-check) with the same budget."""
    from market.trading import budgets as budget_service
    from market.trading import service as trading_service
    from market.trading.schemas import BudgetCreate, CallCreate

    listing = list_call(client, amount=5)
    session = app.state.session.open()
    try:
        view, _token = budget_service.create_budget(
            session,
            BudgetCreate(
                buyer_ref="racer", listing_id=listing["id"],
                per_trade_limit=5, total_limit=5,
            ),
        )
        from market.trading.models import Budget as BudgetModel

        budget = session.get(BudgetModel, view.id)

        first = trading_service.create_call(
            session,
            CallCreate(listing_id=listing["id"], buyer_ref="racer", input="a"),
            app.state.invoker,
            seed_baz=1000,
            budget=budget,
        )
        assert first.status == "succeeded"  # exactly fills the budget

        # The racing second purchase: pre-check would refuse it; the service
        # path (what a racing request executes after its own pre-check passed)
        # must catch it AFTER the hold and refund.
        second = trading_service.create_call(
            session,
            CallCreate(listing_id=listing["id"], buyer_ref="racer", input="b"),
            app.state.invoker,
            seed_baz=1000,
            budget=budget,
        )
        assert second.status == "failed"
        assert "commit time" in second.error
        # Money story: one settle (5), one hold+refund pair that nets to zero.
        session.commit()
    finally:
        session.close()

    assert client.get("/accounts/racer").json()["balance"] == 995
    detail = client.get(f"/budgets/{view.id}").json()
    assert detail["spent_baz"] == 5 and detail["remaining_baz"] == 0
    assert client.get("/ledger/verify").json()["ok"] is True
