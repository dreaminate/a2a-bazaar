"""Adversarial gate tests: a known-bad submission must be rejected.

Each test plants one specific bad card/payload shape and asserts the
matching gate catches it with a stable machine-readable error code.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import make_card, make_payload


def error_code(resp) -> str:
    assert resp.status_code >= 400, f"unexpected success: {resp.text}"
    return resp.json()["error"]["code"]


def test_missing_capabilities_rejected(client: TestClient) -> None:
    resp = client.post("/listings", json=make_payload(make_card(capabilities=None)))
    assert resp.status_code == 422
    assert error_code(resp) == "missing_capabilities"


def test_zero_skills_rejected(client: TestClient) -> None:
    resp = client.post("/listings", json=make_payload(make_card(skills=[])))
    assert resp.status_code == 422
    assert error_code(resp) == "missing_skills"


def test_skill_missing_description_rejected(client: TestClient) -> None:
    bad_skill = {"id": "translate", "name": "Translate"}
    resp = client.post("/listings", json=make_payload(make_card(skills=[bad_skill])))
    assert resp.status_code == 422
    assert error_code(resp) == "invalid_skill"


def test_missing_endpoint_rejected(client: TestClient) -> None:
    resp = client.post("/listings", json=make_payload(make_card(supportedInterfaces=[])))
    assert resp.status_code == 422
    assert error_code(resp) == "missing_endpoint"


def test_non_http_endpoint_url_rejected(client: TestClient) -> None:
    card = make_card(supportedInterfaces=[{"url": "ftp://not-an-agent"}])
    resp = client.post("/listings", json=make_payload(card))
    assert resp.status_code == 422
    assert error_code(resp) == "missing_endpoint"


def test_unknown_card_field_is_ignored(client: TestClient) -> None:
    """Schema-extras are tolerated (real SDK-served cards carry legacy
    fields); the REQUIRED fields stay strictly enforced (see the other gates)."""
    card = make_card()
    card["totallyBogusField"] = 1
    resp = client.post("/listings", json=make_payload(card))
    assert resp.status_code == 201


def test_endpoint_unreachable_rejected(client: TestClient, fake_prober) -> None:
    fake_prober.reachable = False
    resp = client.post("/listings", json=make_payload())
    assert resp.status_code == 400
    assert error_code(resp) == "endpoint_unreachable"
    assert fake_prober.probed == ["http://seller-1.test/"]


def test_duplicate_active_listing_rejected(client: TestClient) -> None:
    first = client.post("/listings", json=make_payload())
    assert first.status_code == 201
    second = client.post("/listings", json=make_payload(make_card(name="clone")))
    assert second.status_code == 409
    assert error_code(second) == "duplicate_listing"


def test_zero_price_rejected(client: TestClient) -> None:
    resp = client.post("/listings", json=make_payload(amount=0))
    assert resp.status_code == 422


def test_non_baz_currency_rejected(client: TestClient) -> None:
    # Mock-money invariant: only sandbox BAZ may ever appear.
    resp = client.post("/listings", json=make_payload(currency="USD"))
    assert resp.status_code == 422


def test_delisted_listing_invisible_everywhere(client: TestClient) -> None:
    listing = client.post("/listings", json=make_payload()).json()
    listing_id = listing["id"]
    seller = {"Authorization": f"Bearer {listing['seller_token']}"}

    # Seller-side writes require the token; strangers are refused.
    assert client.post(f"/listings/{listing_id}/delist").status_code == 403
    forged = client.post(
        f"/listings/{listing_id}/delist", headers={"Authorization": "Bearer baz_seller_forged"}
    )
    assert forged.status_code == 403
    assert error_code(forged) == "seller_auth_rejected"

    resp = client.post(f"/listings/{listing_id}/delist", headers=seller)
    assert resp.status_code == 200
    assert resp.json()["status"] == "delisted"

    # Search must not show it, detail reports it gone.
    assert client.get("/listings").json()["total"] == 0
    assert client.get("/listings").json()["items"] == []
    detail = client.get(f"/listings/{listing_id}")
    assert detail.status_code == 410
    assert error_code(detail) == "listing_delisted"

    # Second delist is a conflict, heartbeat is refused.
    assert client.post(f"/listings/{listing_id}/delist", headers=seller).status_code == 409
    hb = client.post(f"/listings/{listing_id}/heartbeat", headers=seller)
    assert hb.status_code == 409
    assert error_code(hb) == "listing_delisted"


def test_delisted_endpoint_may_relist(client: TestClient) -> None:
    first = client.post("/listings", json=make_payload()).json()
    delist = client.post(
        f"/listings/{first['id']}/delist",
        headers={"Authorization": f"Bearer {first['seller_token']}"},
    )
    assert delist.status_code == 200
    second = client.post("/listings", json=make_payload())
    assert second.status_code == 201
    assert second.json()["id"] != first["id"]
    assert client.get("/listings").json()["total"] == 1


def test_unknown_listing_not_found(client: TestClient) -> None:
    for method, path in (
        ("get", "/listings/does-not-exist"),
        ("post", "/listings/does-not-exist/delist"),
        ("post", "/listings/does-not-exist/heartbeat"),
    ):
        resp = getattr(client, method)(path)
        assert resp.status_code == 404
        assert error_code(resp) == "listing_not_found"


def test_card_with_legacy_unknown_fields_still_lists(client: TestClient) -> None:
    """Real sellers' /.well-known/agent-card.json (SDK-negotiated legacy
    shape) carries extra fields like preferredTransport; submitting such a
    card verbatim must work."""
    payload = make_payload()
    payload["card"]["preferredTransport"] = "JSONRPC"
    payload["card"]["protocolVersion"] = "0.3.0"
    payload["card"]["defaultInputModes"] = ["text"]
    resp = client.post("/listings", json=payload)
    assert resp.status_code == 201, resp.text


def test_legacy_top_level_url_mismatch_rejected(client: TestClient) -> None:
    """A v0.3-shaped card whose top-level url disagrees with its interface
    url registers-but-never-works; admission fails fast instead."""
    payload = make_payload()
    payload["card"]["preferredTransport"] = "JSONRPC"  # legacy shape is fine
    payload["card"]["url"] = "http://127.0.0.1:9999/"
    resp = client.post("/listings", json=payload)
    assert resp.status_code == 422
    assert error_code(resp) == "card_url_mismatch"

    payload["card"]["url"] = "http://seller-1.test/"  # matches the interface
    resp = client.post("/listings", json=payload)
    assert resp.status_code == 201
