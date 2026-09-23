"""Register every scripted seller's AgentCard with the market.

Idempotent: a 409 (duplicate active listing) counts as already registered.
Retries until the market is healthy so it can run as a compose bootstrap job.

Usage:
    uv run python -m bazaar_agents.seed --market http://market:8000 \
        --seller word-counter=http://seller-word-counter:9001/ [...]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

import httpx
from google.protobuf.json_format import MessageToDict

from bazaar_agents.seller import build_agent_card
from bazaar_agents.skills import SELLER_BY_KEY, SELLERS


def parse_seller_args(raw: list[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for item in raw:
        key, _, url = item.partition("=")
        mapping[key.strip()] = url.strip()
    return mapping


async def wait_for_market(
    client: httpx.AsyncClient, market_url: str, timeout: float = 60.0
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            resp = await client.get(f"{market_url}/healthz")
            if resp.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(1.0)
    raise SystemExit(f"market at {market_url} never became healthy")


async def register_sellers(market_url: str, sellers: dict[str, str]) -> int:
    registered = 0
    async with httpx.AsyncClient(timeout=10.0) as client:
        await wait_for_market(client, market_url)
        for spec in SELLERS:
            url = sellers.get(spec.key)
            if url is None:
                continue
            card = build_agent_card(spec, url)
            payload = {
                "card": MessageToDict(card, preserving_proto_field_name=True),
                "pricing": {
                    "model": spec.pricing_model,
                    "amount": spec.price_baz,
                    "currency": "BAZ",
                },
            }
            resp = await client.post(f"{market_url}/listings", json=payload)
            if resp.status_code == 201:
                registered += 1
                print(
                    f"[seed] listed {spec.key} at {url} "
                    f"({spec.pricing_model}, {spec.price_baz} BAZ)"
                )
            elif resp.status_code == 409:
                print(f"[seed] {spec.key} already listed, skipping")
            else:
                print(
                    f"[seed] FAILED to list {spec.key}: "
                    f"{resp.status_code} {resp.text}",
                    file=sys.stderr,
                )
                raise SystemExit(1)
    return registered


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed the market with scripted sellers")
    parser.add_argument("--market", required=True, help="Base URL of the market service")
    parser.add_argument(
        "--seller",
        action="append",
        default=[],
        required=True,
        help="key=url mapping, e.g. word-counter=http://seller-word-counter:9001/",
    )
    args = parser.parse_args()
    sellers = parse_seller_args(args.seller)
    unknown = sorted(set(sellers) - set(SELLER_BY_KEY))
    if unknown:
        raise SystemExit(f"unknown seller keys: {unknown}")
    count = asyncio.run(register_sellers(args.market.rstrip("/"), sellers))
    print(f"[seed] done: {count} newly registered, {len(sellers)} requested")


if __name__ == "__main__":
    main()
