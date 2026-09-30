"""Trading adversarial gates: state machine, settlement discipline, funds."""

from __future__ import annotations

from fastapi.testclient import TestClient

from market.trading import service as trading_service
from market.trading.a2a_connector import SellerTaskSnapshot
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
    client: TestClient, status: str, *, pricing: dict | None = None, deliver_result=None
) -> str:
    listing = client.post("/listings", json=pricing or per_task()).json()
    trade = client.post("/trades/tasks", json={"listing_id": listing["id"], "input": "do it"})
    assert trade.status_code == 201
    trade_id = trade.json()["id"]
    if status == "completed":
        client.app.state.invoker.task_polls = [
            SellerTaskSnapshot(
                state="COMPLETED", a2a_task_id="fake-task-1", result=deliver_result
            )
        ]
        resp = client.post(f"/trades/tasks/{trade_id}/poll")
        assert resp.status_code == 200, resp.text
    assert client.get(f"/trades/{trade_id}").json()["status"] == status
    return trade_id


def test_settle_before_acceptance_blocked(app, client: TestClient) -> None:
    """Plant: call the internal settle path on a task that is only submitted.
    The service guard must refuse (settle requires buyer acceptance)."""
    trade_id = seed_task_in_status(client, "submitted")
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
    trade_id = seed_task_in_status(client, "completed", deliver_result={"n": 1})
    first = client.post(f"/trades/tasks/{trade_id}/accept", json={"note": "looks good"})
    assert first.status_code == 200
    second = client.post(f"/trades/tasks/{trade_id}/accept", json={})
    assert second.status_code == 409
    assert error_code(second) == "invalid_transition"
    assert client.get("/ledger/verify").json()["ok"] is True


def test_strict_transition_table_enforced(app, client: TestClient) -> None:
    """The state machine itself: no illegal jump is ever accepted, whatever
    the driver (poll no longer exposes a way to inject them, so we test the
    machine directly on Trade objects)."""
    from market.trading.models import TASK_TRANSITIONS
    from market.trading.models import Trade as TradeModel

    illegal = [("submitted", "completed"), ("working", "working"), ("working", "accepted"),
               ("completed", "working"), ("accepted", "working"), ("rejected", "completed")]
    for current, target in illegal:
        assert target not in TASK_TRANSITIONS.get(current, set()), (current, target)

    session = app.state.session.open()
    try:
        for current, target in illegal:
            trade = TradeModel(
                id=f"t-{current}-{target}".replace(">", ""),
                kind="task",
                status=current,
                listing_id="x" * 32,
                buyer_ref="gates",
                pricing_model="per_task",
                price_amount=1,
                currency="BAZ",
            )
            try:
                trading_service._transition(trade, target)
                raise AssertionError(f"{current} -> {target} must be rejected")
            except trading_service.TradingError as exc:
                assert exc.code == "invalid_transition"
        session.rollback()
    finally:
        session.close()


def test_transition_table_matches_declared_statuses() -> None:
    """The transition table and the declared status tuples cannot drift.

    Keys are exactly TASK_STATUSES, every target is a declared task status,
    terminal rows are empty, and TERMINAL_STATUSES is the full set of those
    rows (verify_ledger relies on it for the escrow-zero check).
    """
    from market.trading.models import (
        CALL_STATUSES,
        TASK_STATUSES,
        TASK_TRANSITIONS,
        TERMINAL_STATUSES,
    )

    assert set(TASK_TRANSITIONS) == set(TASK_STATUSES)
    assert not set(TASK_STATUSES) & set(CALL_STATUSES)
    for status, targets in TASK_TRANSITIONS.items():
        assert targets <= set(TASK_STATUSES), (status, targets)
    # TERMINAL_STATUSES spans both kinds: task terminals (empty rows in the
    # table) plus every call status except the non-terminal `pending`.
    task_terminals = {s for s, targets in TASK_TRANSITIONS.items() if not targets}
    call_terminals = set(CALL_STATUSES) - {"pending"}
    assert set(TERMINAL_STATUSES) == task_terminals | call_terminals


def test_poll_rejected_on_call_trades(client: TestClient) -> None:
    listing = client.post("/listings", json=per_call()).json()
    trade = client.post("/trades/calls", json={"listing_id": listing["id"], "input": "x"})
    assert trade.status_code == 201
    resp = client.post(f"/trades/tasks/{trade.json()['id']}/poll")
    assert resp.status_code == 409
    assert error_code(resp) == "not_a_task"


def test_poll_after_acceptance_is_terminal(client: TestClient) -> None:
    trade_id = seed_task_in_status(client, "completed", deliver_result={"n": 1})
    client.post(f"/trades/tasks/{trade_id}/accept", json={})
    resp = client.post(f"/trades/tasks/{trade_id}/poll")
    assert resp.status_code == 409
    assert error_code(resp) == "invalid_transition"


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
    trade_id = seed_task_in_status(client, "completed", deliver_result="ok")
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
    delist = client.post(
        f"/listings/{listing['id']}/delist",
        headers={"Authorization": f"Bearer {listing['seller_token']}"},
    )
    assert delist.status_code == 200
    resp = client.post("/trades/calls", json={"listing_id": listing["id"], "input": "x"})
    assert resp.status_code == 410
    assert error_code(resp) == "listing_delisted"


def test_reseed_existing_account_rejected(client: TestClient) -> None:
    client.post("/accounts", json={"ref": "rich", "amount": 50})
    resp = client.post("/accounts", json={"ref": "rich", "amount": 50})
    assert resp.status_code == 409
    assert error_code(resp) == "account_exists"
    assert client.get("/accounts/rich").json()["balance"] == 50
