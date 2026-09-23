"""Health and root endpoint contract tests for the Phase 0 skeleton."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_healthz_ok(client: TestClient) -> None:
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "a2a-bazaar-market"


def test_root_advertises_mock_currency(client: TestClient) -> None:
    body = client.get("/").json()
    # Money must always be advertised as the mock sandbox currency.
    assert body["currency"] == "BAZ"
    assert body["service"] == "a2a-bazaar-market"


def test_cors_allowed_for_playground_dev_origin(client: TestClient) -> None:
    resp = client.options(
        "/healthz",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == "http://localhost:5173"
