"""Happy-path flows: register → search/compare → detail → heartbeat → liveness."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from market.registry.models import Listing
from tests.conftest import make_card, make_payload


def register(
    client: TestClient, *, name: str, url: str, amount: int, model: str, tags: list[str]
) -> dict:
    card = make_card(
        name=name,
        description=f"{name} capability",
        supportedInterfaces=[{"url": url}],
        skills=[
            {
                "id": f"{name}-skill",
                "name": name,
                "description": f"{name} does the thing",
                "tags": tags,
            }
        ],
    )
    resp = client.post("/listings", json=make_payload(card, model=model, amount=amount))
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_register_returns_full_view(client: TestClient) -> None:
    view = register(
        client,
        name="translator",
        url="http://seller-1.test/",
        amount=5,
        model="per_call",
        tags=["translation"],
    )
    assert view["agent_name"] == "translator"
    assert view["endpoint_url"] == "http://seller-1.test/"
    assert view["pricing"] == {"model": "per_call", "amount": 5, "currency": "BAZ"}
    assert view["skills"][0]["id"] == "translator-skill"
    assert view["status"] == "active"
    assert view["online"] is True
    # The seller token is issued once at registration and authorizes
    # seller-side write operations (delist, heartbeat).
    assert view["seller_token"].startswith("baz_seller_")
    # Detail round-trips the same view — minus the one-time seller token,
    # which must never appear outside the registration response.
    detail = client.get(f"/listings/{view['id']}")
    assert detail.status_code == 200
    assert detail.json() == {k: v for k, v in view.items() if k != "seller_token"}


def test_search_compare_and_sort(client: TestClient) -> None:
    register(client, name="translator", url="http://s1.test/", amount=5,
             model="per_call", tags=["translation"])
    register(client, name="summarizer", url="http://s2.test/", amount=8,
             model="per_task", tags=["nlp"])
    register(client, name="csv-analyzer", url="http://s3.test/", amount=3,
             model="per_call", tags=["data"])

    # Free-text search narrows to the matching capability.
    hits = client.get("/listings", params={"query": "translat"}).json()
    assert [v["agent_name"] for v in hits["items"]] == ["translator"]

    # Tag filter narrows independently.
    hits = client.get("/listings", params={"tag": "nlp"}).json()
    assert [v["agent_name"] for v in hits["items"]] == ["summarizer"]

    # Price comparison: ascending and descending across models.
    asc = client.get("/listings", params={"sort": "price_asc"}).json()["items"]
    assert [v["pricing"]["amount"] for v in asc] == [3, 5, 8]
    desc = client.get("/listings", params={"sort": "price_desc"}).json()["items"]
    assert [v["pricing"]["amount"] for v in desc] == [8, 5, 3]


def test_heartbeat_refresh_and_staleness(app, client: TestClient) -> None:
    view = register(client, name="translator", url="http://s1.test/", amount=5,
                    model="per_call", tags=["t"])

    # A stale last_seen (beyond TTL) marks the listing offline and filters it.
    session = app.state.session.open()
    try:
        row = session.get(Listing, view["id"])
        assert row is not None
        row.last_seen_at = datetime.now(UTC) - timedelta(seconds=600)
        session.commit()
    finally:
        session.close()

    stale = client.get("/listings", params={"online": "true"}).json()
    assert stale["total"] == 0
    assert client.get(f"/listings/{view['id']}").json()["online"] is False

    # Heartbeat brings it back online (seller token required).
    bare = client.post(f"/listings/{view['id']}/heartbeat")
    assert bare.status_code == 403
    hb = client.post(
        f"/listings/{view['id']}/heartbeat",
        headers={"Authorization": f"Bearer {view['seller_token']}"},
    )
    assert hb.status_code == 200
    assert hb.json()["online"] is True
    assert client.get("/listings", params={"online": "true"}).json()["total"] == 1
