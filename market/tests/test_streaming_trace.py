"""A2A streaming telemetry: seller event traces land on the trade view."""

from __future__ import annotations

from fastapi.testclient import TestClient

from market.trading.invoker import FakeInvoker, InvocationResult, SellerTaskSnapshot
from tests.conftest import make_card, make_payload


def test_call_trade_records_stream_trace(app, client: TestClient) -> None:
    app.state.invoker.result = InvocationResult(
        ok=True, output={"echo": True}, events=("message",)
    )
    listing = client.post("/listings", json=make_payload(make_card())).json()
    trade = client.post("/trades/calls", json={"listing_id": listing["id"]})
    assert trade.status_code == 201
    assert trade.json()["a2a_events"] == ["message"]


def test_task_trade_records_stream_trace(app, client: TestClient) -> None:
    app.state.invoker = FakeInvoker(
        task_start=SellerTaskSnapshot(
            state="COMPLETED",
            a2a_task_id="stream-task-1",
            result={"done": True},
            events=("task:working", "artifact", "status:completed"),
        )
    )
    listing = client.post(
        "/listings", json=make_payload(make_card(), model="per_task")
    ).json()
    trade = client.post("/trades/tasks", json={"listing_id": listing["id"]})
    assert trade.status_code == 201
    body = trade.json()
    assert body["status"] == "completed"
    assert body["result"] == {"done": True}
    assert body["a2a_events"] == ["task:working", "artifact", "status:completed"]


def test_trades_without_events_keep_empty_trace(client: TestClient) -> None:
    listing = client.post("/listings", json=make_payload(make_card())).json()
    trade = client.post("/trades/calls", json={"listing_id": listing["id"]})
    assert trade.status_code == 201
    assert trade.json()["a2a_events"] == []
