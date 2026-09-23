"""Compose smoke test: assert the full trade loop over the running stack.

Usage:
    uv run python -m bazaar_agents.smoke --market http://market:8000

Exits 0 on PASS, 1 on any failure. HTTP-only — it exercises exactly what a
fresh `docker compose up` gives you.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

import httpx

EXPECTED_SELLERS = 5


def fail(step: str, detail: str) -> None:
    print(f"SMOKE: FAIL at {step}: {detail}", file=sys.stderr)
    sys.exit(1)


async def wait_healthy(http: httpx.AsyncClient, market: str, timeout: float = 90.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if (await http.get(f"{market}/healthz")).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(1.0)
    fail("healthz", f"market at {market} not healthy within {timeout}s")


async def run(market: str) -> None:
    async with httpx.AsyncClient(timeout=20.0) as http:
        await wait_healthy(http, market)

        listings = (await http.get(f"{market}/listings", params={"sort": "price_asc"})).json()
        if listings["total"] < EXPECTED_SELLERS:
            fail("listings", f"expected >= {EXPECTED_SELLERS} listings, got {listings['total']}")
        per_call = [v for v in listings["items"] if v["pricing"]["model"] == "per_call"]
        per_task = [v for v in listings["items"] if v["pricing"]["model"] == "per_task"]
        if not per_call or not per_task:
            fail("listings", "need at least one per_call and one per_task listing")
        cheapest_call, task_pick = per_call[0], per_task[0]
        print(f"  listings: {listings['total']} (call={cheapest_call['agent_name']}, "
              f"task={task_pick['agent_name']})")

        call = await http.post(
            f"{market}/trades/calls",
            json={
                "listing_id": cheapest_call["id"],
                "buyer_ref": "smoke",
                "input": "the quick brown fox jumps over the lazy dog",
            },
        )
        if call.status_code != 201 or call.json()["status"] != "succeeded":
            fail("instant call", f"{call.status_code} {call.text}")
        call_price = call.json()["price_amount"]
        print(f"  instant call: succeeded ({call_price} BAZ) -> settled")

        task = await http.post(
            f"{market}/trades/tasks",
            json={"listing_id": task_pick["id"], "buyer_ref": "smoke", "input": (
                "Agents list capabilities on the market. "
                "Buyers discover them and compare prices. "
                "A trade freezes funds in escrow until acceptance."
            )},
        )
        if task.status_code != 201:
            fail("task create", f"{task.status_code} {task.text}")
        task_id = task.json()["id"]
        status = task.json()["status"]

        for _ in range(40):
            if status == "completed":
                break
            await asyncio.sleep(0.5)
            poll = await http.post(f"{market}/trades/tasks/{task_id}/poll")
            if poll.status_code != 200:
                fail("task poll", f"{poll.status_code} {poll.text}")
            status = poll.json()["status"]
        if status != "completed":
            fail("task completion", f"final status {status}")
        task_price = (await http.get(f"{market}/trades/{task_id}")).json()["price_amount"]
        print(f"  async task: delivered and completed ({task_price} BAZ held)")

        accept = await http.post(
            f"{market}/trades/tasks/{task_id}/accept", json={"buyer_ref": "smoke"}
        )
        if accept.status_code != 200 or accept.json()["status"] != "accepted":
            fail("accept", f"{accept.status_code} {accept.text}")
        print("  acceptance: escrow settled to seller")

        balance = (await http.get(f"{market}/accounts/smoke")).json()["balance"]
        expected = 1000 - call_price - task_price
        if balance != expected:
            fail("balance", f"smoke buyer has {balance} BAZ, expected {expected}")
        print(f"  balance: {balance} BAZ (1000 - {call_price} - {task_price})")

        verify = (await http.get(f"{market}/ledger/verify")).json()
        if not verify["ok"]:
            fail("ledger verify", str(verify["violations"]))
        print(f"  ledger: {verify['checked_entries']} entries, integrity OK")

        # Append-only gate spot check is covered by unit tests; here we assert
        # the ledger only ever grew (seq strictly increasing, newest first).
        feed = (await http.get(f"{market}/ledger", params={"limit": 1000})).json()
        seqs = [e["seq"] for e in feed["items"]]
        if seqs != sorted(seqs, reverse=True):
            fail("ledger feed", "sequence not strictly descending")
        print("SMOKE: PASS")


def main() -> None:
    parser = argparse.ArgumentParser(description="a2a-bazaar compose smoke test")
    parser.add_argument("--market", required=True)
    args = parser.parse_args()
    asyncio.run(run(args.market.rstrip("/")))


if __name__ == "__main__":
    main()
