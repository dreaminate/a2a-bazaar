"""A2A push notifications: per-trade webhook tokens and state mirroring.

The webhook is the authenticated rebirth of seller-driven delivery: the
market mints a token per task trade (only its digest is stored), the seller
presents it in X-A2A-Notification-Token, and the payload mirrors through the
SAME core as polling — auto-acceptance and the errored-deliverable gate
included.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_card, make_payload

KNOWN_TOKEN = "push-token-known-0123456789abcdef"


def push_headers(token: str) -> dict[str, str]:
    return {"X-A2A-Notification-Token": token}


def list_task(client: TestClient, name: str, amount: int) -> str:
    listing = client.post(
        "/listings",
        json=make_payload(
            make_card(
                name=name, supportedInterfaces=[{"url": f"http://{name}.test/"}]
            ),
            model="per_task",
            amount=amount,
        ),
    ).json()
    return listing["id"]


class _FakeU:
    def __init__(self, value: str) -> None:
        self.hex = value


def make_task_with_token(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    listing_id: str,
    buyer: str = "push-buyer",
) -> dict:
    """Create a task trade whose push token we know.

    service.py mints uuids in a fixed order (trade id, then push token); a
    module-local uuid shim hands out deterministic values without touching
    the global uuid module (ledger entry ids stay real).
    """
    from market.trading import service as svc

    seq = iter(["e" * 32, KNOWN_TOKEN])

    class UuidShim:
        @staticmethod
        def uuid4() -> _FakeU:
            return _FakeU(next(seq))

    monkeypatch.setattr(svc, "uuid", UuidShim)
    return client.post(
        "/trades/tasks", json={"listing_id": listing_id, "buyer_ref": buyer}
    ).json()


def task_payload(state: str, result_text: str | None = None) -> dict:
    """Build a push payload exactly as protobuf-JSON renders it (enum names
    carry the TASK_STATE_ prefix — the shape real sellers send)."""
    state = state if state.startswith("TASK_STATE_") else f"TASK_STATE_{state}"
    artifacts = (
        [{"artifactId": "result", "name": "r", "parts": [{"text": result_text}]}]
        if result_text is not None
        else []
    )
    return {
        "task": {
            "id": "t1",
            "contextId": "c1",
            "status": {"state": state},
            "artifacts": artifacts,
        }
    }


def test_push_without_or_wrong_token_rejected(client: TestClient) -> None:
    listing_id = list_task(client, "gate-seller", 6)
    trade = client.post(
        "/trades/tasks", json={"listing_id": listing_id}
    ).json()

    resp = client.post(f"/a2a/push/{trade['id']}", json=task_payload("WORKING"))
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "push_token_required"
    forged = client.post(
        f"/a2a/push/{trade['id']}",
        json=task_payload("WORKING"),
        headers=push_headers("forged"),
    )
    assert forged.status_code == 403
    assert forged.json()["error"]["code"] == "push_token_rejected"
    assert client.post("/a2a/push/nope", json={}).status_code == 404


def test_push_drives_state_result_and_terminal_duplicates(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing_id = list_task(client, "drive-seller", 6)
    trade = make_task_with_token(client, monkeypatch, listing_id)

    working = client.post(
        f"/a2a/push/{trade['id']}",
        json=task_payload("WORKING"),
        headers=push_headers(KNOWN_TOKEN),
    )
    assert working.status_code == 200
    assert working.json()["status"] == "working"

    done = client.post(
        f"/a2a/push/{trade['id']}",
        json=task_payload("COMPLETED", '{"ok": true, "summary": "pushed"}'),
        headers=push_headers(KNOWN_TOKEN),
    )
    assert done.status_code == 200
    assert done.json()["status"] == "completed"
    assert done.json()["result"] == {"ok": True, "summary": "pushed"}

    accepted = client.post(
        f"/trades/tasks/{trade['id']}/accept", json={"buyer_ref": "push-buyer"}
    )
    assert accepted.status_code == 200
    # Terminal trade: a late duplicate push is an invalid transition.
    late = client.post(
        f"/a2a/push/{trade['id']}",
        json=task_payload("WORKING"),
        headers=push_headers(KNOWN_TOKEN),
    )
    assert late.status_code == 409
    assert client.get("/ledger/verify").json()["ok"] is True


def test_push_auto_accepts_under_budget_with_quality_gate(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing_id = list_task(client, "budget-seller", 5)
    grant = client.post(
        "/budgets",
        json={"buyer_ref": "push-auto", "per_trade_limit": 5, "total_limit": 5},
    ).json()
    # budgets.buy_within_budget re-imports create_task from service; the shim
    # patches service.uuid so the buy path mints the known token as well.
    from market.trading import service as svc

    seq = iter(["d" * 32, KNOWN_TOKEN])

    class UuidShim:
        @staticmethod
        def uuid4() -> _FakeU:
            return _FakeU(next(seq))

    monkeypatch.setattr(svc, "uuid", UuidShim)
    trade = client.post(
        f"/budgets/{grant['id']}/buy",
        json={
            "grant_token": grant["grant_token"],
            "listing_id": listing_id,
            "input": "x",
        },
    ).json()

    rejected = client.post(
        f"/a2a/push/{trade['id']}",
        json=task_payload("COMPLETED", '{"ok": false, "error": "boom"}'),
        headers=push_headers(KNOWN_TOKEN),
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    assert "auto-rejected" in rejected.json()["reject_reason"]
    assert client.get("/accounts/push-auto").json()["balance"] == 1000
    assert client.get("/ledger/verify").json()["ok"] is True


def test_artifact_only_push_is_a_no_op(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing_id = list_task(client, "artifact-seller", 6)
    trade = make_task_with_token(client, monkeypatch, listing_id)
    resp = client.post(
        f"/a2a/push/{trade['id']}",
        json={
            "artifactUpdate": {
                "taskId": "t1",
                "artifact": {"parts": [{"text": "chunk"}]},
            }
        },
        headers=push_headers(KNOWN_TOKEN),
    )
    assert resp.status_code == 200
    assert resp.json()["status"] in ("submitted", "working")


def test_timeout_parks_the_trade_when_push_is_configured(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SSE timeout + push webhook => the trade PARKS in working instead of
    failing; the terminal push then completes (and auto-accepts) it."""
    from market.trading.a2a_connector import SellerTaskSnapshot

    listing_id = list_task(client, "slow-seller", 5)
    grant = client.post(
        "/budgets",
        json={"buyer_ref": "park-buyer", "per_trade_limit": 5, "total_limit": 5},
    ).json()
    from market.trading import service as svc

    seq = iter(["c" * 32, KNOWN_TOKEN])

    class UuidShim:
        @staticmethod
        def uuid4() -> _FakeU:
            return _FakeU(next(seq))

    monkeypatch.setattr(svc, "uuid", UuidShim)

    client.app.state.invoker.task_start = SellerTaskSnapshot(
        state="WORKING",
        a2a_task_id="slow-task-1",
        timed_out=True,
        error="a2a timeout: seller still working",
        events=("task:working",),
    )
    trade = client.post(
        f"/budgets/{grant['id']}/buy",
        json={
            "grant_token": grant["grant_token"],
            "listing_id": listing_id,
            "input": "slow work",
        },
    ).json()
    assert trade["status"] == "working"  # parked, funds held, no refund
    assert "timeout-parked" in " ".join(trade["a2a_events"])
    assert client.get("/accounts/park-buyer").json()["balance"] == 995

    delivered = client.post(
        f"/a2a/push/{trade['id']}",
        json=task_payload("COMPLETED", '{"ok": true, "summary": "finally"}'),
        headers=push_headers(KNOWN_TOKEN),
    )
    assert delivered.status_code == 200
    assert delivered.json()["status"] == "accepted"  # auto-accept under budget
    assert delivered.json()["error"] is None
    assert client.get("/ledger/verify").json()["ok"] is True


def test_timeout_without_push_fails_and_refunds(app, client: TestClient) -> None:
    """No push configured (public_url=None) => timeout keeps the old honest
    semantics: failed trade, refunded hold."""
    from market.trading import service as svc
    from market.trading.a2a_connector import SellerTaskSnapshot
    from market.trading.schemas import TaskCreate

    listing = client.post(
        "/listings",
        json=make_payload(
            make_card(
                name="slow-nopush", supportedInterfaces=[{"url": "http://sn.test/"}]
            ),
            model="per_task",
            amount=5,
        ),
    ).json()
    session = app.state.session.open()
    try:
        app.state.invoker.task_start = SellerTaskSnapshot(
            state="WORKING", timed_out=True, error="a2a timeout"
        )
        trade = svc.create_task(
            session,
            TaskCreate(listing_id=listing["id"], buyer_ref="nopush", input="x"),
            app.state.invoker,
            seed_baz=1000,
            public_url=None,
        )
        assert trade.status == "failed"
        session.commit()
    finally:
        session.close()
    assert client.get("/accounts/nopush").json()["balance"] == 1000


def test_poll_of_a_timed_out_seller_is_a_no_op(client: TestClient) -> None:
    from market.trading.a2a_connector import SellerTaskSnapshot

    listing_id = list_task(client, "slow-poll", 5)
    client.app.state.invoker.task_start = SellerTaskSnapshot(
        state="SUBMITTED", a2a_task_id="slow-task-2"
    )
    trade = client.post(
        "/trades/tasks", json={"listing_id": listing_id, "buyer_ref": "poll-wait"}
    ).json()
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(
            state="WORKING",
            a2a_task_id="slow-task-2",
            timed_out=True,
            error="a2a timeout while polling",
        )
    ]
    polled = client.post(f"/trades/tasks/{trade['id']}/poll")
    assert polled.status_code == 200
    assert polled.json()["status"] == "submitted"  # unchanged: seller is slow


def test_push_backfills_the_seller_task_id_for_parked_trades(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parked trade lost the seller task id (timeout before any event);
    the first push reveals it, restoring the polling escape hatch."""
    from market.trading.a2a_connector import SellerTaskSnapshot

    listing_id = list_task(client, "park-id", 5)
    from market.trading import service as svc

    seq = iter(["b" * 32, KNOWN_TOKEN])

    class UuidShim:
        @staticmethod
        def uuid4() -> _FakeU:
            return _FakeU(next(seq))

    monkeypatch.setattr(svc, "uuid", UuidShim)
    client.app.state.invoker.task_start = SellerTaskSnapshot(
        state="WORKING", timed_out=True, error="a2a timeout: nothing arrived"
    )
    trade = client.post(
        "/trades/tasks", json={"listing_id": listing_id, "buyer_ref": "park-id"}
    ).json()
    assert trade["status"] == "working"  # parked

    touched = client.post(
        f"/a2a/push/{trade['id']}",
        json={"statusUpdate": {"taskId": "seller-task-9",
                                "status": {"state": "TASK_STATE_WORKING"}}},
        headers=push_headers(KNOWN_TOKEN),
    )
    assert touched.status_code == 200
    # The trade can now be resolved by polling if the seller never pushes again.
    client.app.state.invoker.task_polls = [
        SellerTaskSnapshot(
            state="COMPLETED", a2a_task_id="seller-task-9", result={"late": True}
        )
    ]
    polled = client.post(f"/trades/tasks/{trade['id']}/poll")
    assert polled.status_code == 200
    assert polled.json()["status"] == "completed"
    assert polled.json()["result"] == {"late": True}
