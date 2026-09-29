"""Shared buyer-identity helpers for the demo agents.

Every CLI agent registers a FRESH buyer identity per run (unique ref, one-time
API token) and presents it as a Bearer token on money-affecting calls —
exercising the market's authn path end to end while staying re-runnable
against a long-lived market (unique refs never collide with claimed buyers).
"""

from __future__ import annotations

import uuid

import httpx


def fresh_ref(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def register_buyer(http: httpx.AsyncClient, market: str, ref: str) -> str:
    """Claim `ref`; returns the API token (raises on conflict)."""
    resp = await http.post(f"{market}/buyers", json={"ref": ref})
    if resp.status_code != 201:
        raise SystemExit(
            f"[identity] could not register buyer '{ref}': "
            f"{resp.status_code} {resp.text}"
        )
    return resp.json()["api_token"]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


__all__ = ["bearer", "fresh_ref", "register_buyer"]
