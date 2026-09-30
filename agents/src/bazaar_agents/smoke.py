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

from bazaar_agents.identity import bearer, fresh_ref, register_buyer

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
    buyer = fresh_ref("smoke")
    await wait_healthy(httpx.AsyncClient(timeout=20.0), market)  # cheap probe
    async with httpx.AsyncClient(timeout=20.0) as plain:
        token = await register_buyer(plain, market, buyer)
    print(f"  buyer: {buyer} registered (claimed identity, API token held)")

    # Auth gates: a claimed buyer without (or with a wrong) token is refused.
    # (Wait for the seeder first: on cold stacks the catalog may still be
    # empty when we get here.)
    async with httpx.AsyncClient(timeout=20.0) as bare:
        listings0: dict = {}
        for _ in range(60):
            listings0 = (await bare.get(f"{market}/listings", params={"sort": "price_asc"})).json()
            if listings0.get("total", 0) >= EXPECTED_SELLERS:
                break
            await asyncio.sleep(1.0)
        if listings0.get("total", 0) < EXPECTED_SELLERS:
            fail("listings", f"seeder never filled the catalog (got {listings0.get('total')})")
        probe = listings0["items"][0]
        no_token = await bare.post(
            f"{market}/trades/calls",
            json={"listing_id": probe["id"], "buyer_ref": buyer},
        )
        if no_token.status_code != 401:
            fail("buyer auth", f"missing token: expected 401, got {no_token.status_code}")
        bad_token = await bare.post(
            f"{market}/trades/calls",
            json={"listing_id": probe["id"], "buyer_ref": buyer},
            headers={"Authorization": "Bearer baz_forged"},
        )
        if bad_token.status_code != 403:
            fail("buyer auth", f"wrong token: expected 403, got {bad_token.status_code}")
    print("  buyer auth: missing token -> 401, forged token -> 403")

    async with httpx.AsyncClient(timeout=20.0, headers=bearer(token)) as http:
        await wait_healthy(http, market)

        # The catalog was awaited above (seeder is a separate one-shot
        # container and CI cold starts are slow); refresh it once more.
        listings = (await http.get(f"{market}/listings", params={"sort": "price_asc"})).json()
        if listings.get("total", 0) < EXPECTED_SELLERS:
            fail("listings", f"expected >= {EXPECTED_SELLERS} listings, got {listings['total']}")
        per_call = [v for v in listings["items"] if v["pricing"]["model"] == "per_call"]
        # Exclude the smoke-profile fixtures: they would otherwise be valid
        # price_asc contenders for per_task[0] and stall or derail the main loop.
        fixture_names = {"hung-summarizer", "ask-summarizer"}
        per_task = [
            v
            for v in listings["items"]
            if v["pricing"]["model"] == "per_task" and v["agent_name"] not in fixture_names
        ]
        if not per_call or not per_task:
            fail("listings", "need at least one per_call and one per_task listing")
        cheapest_call, task_pick = per_call[0], per_task[0]
        print(f"  listings: {listings['total']} (call={cheapest_call['agent_name']}, "
              f"task={task_pick['agent_name']})")

        call = await http.post(
            f"{market}/trades/calls",
            json={
                "listing_id": cheapest_call["id"],
                "buyer_ref": buyer,
                "input": "the quick brown fox jumps over the lazy dog",
            },
        )
        if call.status_code != 201 or call.json()["status"] != "succeeded":
            fail("instant call", f"{call.status_code} {call.text}")
        call_price = call.json()["price_amount"]
        if not call.json().get("a2a_events"):
            fail("a2a streaming", "instant call captured no seller stream events")
        print(f"  instant call: succeeded ({call_price} BAZ) -> settled "
              f"[stream: {' -> '.join(call.json()['a2a_events'])}]")

        task = await http.post(
            f"{market}/trades/tasks",
            json={"listing_id": task_pick["id"], "buyer_ref": buyer, "input": (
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
            f"{market}/trades/tasks/{task_id}/accept", json={"buyer_ref": buyer}
        )
        if accept.status_code != 200 or accept.json()["status"] != "accepted":
            fail("accept", f"{accept.status_code} {accept.text}")
        print("  acceptance: escrow settled to seller")

        balance = (await http.get(f"{market}/accounts/{buyer}")).json()["balance"]
        expected = 1000 - call_price - task_price
        if balance != expected:
            fail("balance", f"smoke buyer has {balance} BAZ, expected {expected}")
        print(f"  balance: {balance} BAZ (1000 - {call_price} - {task_price})")

        verify = (await http.get(f"{market}/ledger/verify")).json()
        if not verify["ok"]:
            fail("ledger verify", str(verify["violations"]))
        print(f"  ledger: {verify['checked_entries']} entries, integrity OK")

        # --- v0.2: pre-authorized budget + autonomous purchasing -------------
        budget = (
            await http.post(
                f"{market}/budgets",
                json={
                    "buyer_ref": buyer,
                    "listing_id": cheapest_call["id"],
                    "per_trade_limit": call_price,
                    "total_limit": call_price,
                    "auto_accept": True,
                },
            )
        ).json()
        auto_call = await http.post(
            f"{market}/budgets/{budget['id']}/buy",
            json={
                "grant_token": budget["grant_token"],
                "input": "smoke autonomous purchase",
            },
        )
        if auto_call.status_code != 201 or auto_call.json()["status"] != "succeeded":
            fail("budget purchase", f"{auto_call.status_code} {auto_call.text}")
        detail = (await http.get(f"{market}/budgets/{budget['id']}")).json()
        if detail["spent_baz"] != call_price or detail["remaining_baz"] != 0:
            fail("budget accounting", str(detail))
        over = await http.post(
            f"{market}/budgets/{budget['id']}/buy",
            json={"grant_token": budget["grant_token"], "input": "one too many"},
        )
        if over.status_code != 422:
            fail("budget exhaustion", f"expected 422, got {over.status_code} {over.text}")
        forged = await http.post(
            f"{market}/budgets/{budget['id']}/buy",
            json={"grant_token": "forged", "input": "no"},
        )
        if forged.status_code != 403:
            fail("budget token gate", f"expected 403, got {forged.status_code}")
        auto_balance = (await http.get(f"{market}/accounts/{buyer}")).json()["balance"]
        if auto_balance != balance - call_price:
            fail(
                "budget balance",
                f"smoke buyer has {auto_balance} BAZ, expected {balance - call_price}",
            )
        print(f"  budget: autonomous buy settled ({call_price} BAZ), "
              "over-limit refused, forged token rejected")

        # --- v0.3: buyer-side orchestration across two sellers ----------------
        chain_budget = (
            await http.post(
                f"{market}/budgets",
                json={
                    "buyer_ref": buyer,
                    "listing_id": None,
                    "per_trade_limit": task_price,
                    "total_limit": task_price,
                    "auto_accept": True,
                },
            )
        ).json()
        chain_task = await http.post(
            f"{market}/budgets/{chain_budget['id']}/buy",
            json={
                "grant_token": chain_budget["grant_token"],
                "listing_id": task_pick["id"],
                "input": "Agents sell capabilities. The orchestrator chains "
                "sellers by feeding one output into the next input.",
            },
        )
        if chain_task.status_code != 201:
            fail("chain task buy", f"{chain_task.status_code} {chain_task.text}")
        chain_status = chain_task.json()["status"]
        for _ in range(40):
            if chain_status == "accepted":
                break
            await asyncio.sleep(0.5)
            chain_status = (
                await http.post(f"{market}/trades/tasks/{chain_task.json()['id']}/poll")
            ).json()["status"]
        if chain_status != "accepted":
            fail("chain task auto-accept", f"final status {chain_status}")
        # The compose stack delays text-summarizer by 250ms: with a
        # push-notification webhook registered the terminal state arrives
        # without ANY polling. Assert that directly.
        push_budget = (
            await http.post(
                f"{market}/budgets",
                json={
                    "buyer_ref": buyer,
                    "listing_id": None,
                    "per_trade_limit": task_price,
                    "total_limit": task_price,
                    "auto_accept": True,
                },
            )
        ).json()
        push_trade = await http.post(
            f"{market}/budgets/{push_budget['id']}/buy",
            json={
                "grant_token": push_budget["grant_token"],
                "listing_id": task_pick["id"],
                "input": "The seller finishes later; the market never polls.",
            },
        )
        if push_trade.status_code != 201:
            fail("push task buy", f"{push_trade.status_code} {push_trade.text}")
        push_id = push_trade.json()["id"]
        push_status = "fresh"
        for _ in range(20):  # waiting, NOT polling
            await asyncio.sleep(0.5)
            push_status = (await http.get(f"{market}/trades/{push_id}")).json()["status"]
            if push_status == "accepted":
                break
        if push_status != "accepted":
            fail("push delivery", f"no-poll status {push_status}")
        print("  push notification: task accepted with zero poll calls")
        chain_detail = (
            await http.get(f"{market}/trades/{chain_task.json()['id']}")
        ).json()
        summary = chain_detail["result"]["summary"]

        chain_call = await http.post(
            f"{market}/trades/calls",
            json={"listing_id": cheapest_call["id"], "buyer_ref": buyer, "input": summary},
        )
        if chain_call.status_code != 201 or chain_call.json()["status"] != "succeeded":
            fail("chain call", f"{chain_call.status_code} {chain_call.text}")
        words = chain_call.json()["result"]["words"]
        if not isinstance(words, int) or words <= 0:
            fail("chain output", f"unexpected word count {words!r}")
        print(
            f"  orchestration: {task_pick['agent_name']} -> summary -> "
            f"{cheapest_call['agent_name']} counted {words} words "
            f"({task_price}+{call_price} BAZ)"
        )

        # --- v0.6: buyer cancel escapes a stuck task (refund + remote A2A
        # cancel). The hung fixture stalls 60s in WORKING; the market parks
        # the trade at its 15s seller timeout, and the buyer cancels instead
        # of waiting — money back, capacity free, seller told to stop.
        hung = None
        for _ in range(30):  # seeder-hung lands its listing a beat later
            items = (await http.get(f"{market}/listings")).json()["items"]
            hung = next(
                (v for v in items if v["agent_name"] == "hung-summarizer"), None
            )
            if hung is not None:
                break
            await asyncio.sleep(1.0)
        if hung is None:
            fail("hung seller", "hung-summarizer listing never appeared")
        before_cancel = (await http.get(f"{market}/accounts/{buyer}")).json()["balance"]
        stuck = await http.post(
            f"{market}/trades/tasks",
            json={
                "listing_id": hung["id"],
                "buyer_ref": buyer,
                "input": "The seller stalls for 60s; the buyer cancels instead of waiting.",
            },
        )
        if stuck.status_code != 201 or stuck.json()["status"] not in ("submitted", "working"):
            fail("stuck task buy", f"{stuck.status_code} {stuck.text}")
        stuck_id = stuck.json()["id"]
        canceled = await http.post(
            f"{market}/trades/tasks/{stuck_id}/cancel",
            json={"buyer_ref": buyer, "reason": "smoke: seller hung"},
        )
        if canceled.status_code != 200 or canceled.json()["status"] != "canceled":
            fail("cancel", f"{canceled.status_code} {canceled.text}")
        if canceled.json()["reject_reason"] != "smoke: seller hung":
            fail("cancel reason", str(canceled.json()["reject_reason"]))
        if "a2a:cancel-sent" not in canceled.json()["a2a_events"]:
            fail(
                "remote cancel",
                f"expected a2a:cancel-sent, got {canceled.json()['a2a_events']}",
            )
        after_cancel = (await http.get(f"{market}/accounts/{buyer}")).json()["balance"]
        if after_cancel != before_cancel:
            fail(
                "cancel refund",
                f"balance {after_cancel} != {before_cancel} (escrow did not refund)",
            )
        print("  cancel: stuck task canceled, remote cancel delivered, escrow refunded")

        # --- v0.6.2: the INPUT_REQUIRED answer loop. The ask fixture parks
        # its task in INPUT_REQUIRED; the buyer answers via /input; the
        # seller resumes and delivers; the buyer accepts and settles.
        ask = None
        for _ in range(30):  # seeder-fixtures lands its listing a beat later
            items = (await http.get(f"{market}/listings")).json()["items"]
            ask = next(
                (v for v in items if v["agent_name"] == "ask-summarizer"), None
            )
            if ask is not None:
                break
            await asyncio.sleep(1.0)
        if ask is None:
            fail("ask seller", "ask-summarizer listing never appeared")
        before_answer = (await http.get(f"{market}/accounts/{buyer}")).json()["balance"]
        asked = await http.post(
            f"{market}/trades/tasks",
            json={
                "listing_id": ask["id"],
                "buyer_ref": buyer,
                "input": "summarize what I answer with",
            },
        )
        if asked.status_code != 201:
            fail("ask task buy", f"{asked.status_code} {asked.text}")
        asked_id = asked.json()["id"]
        if asked.json()["status"] != "input_required":
            fail("ask park", f"expected input_required, got {asked.json()['status']}")
        after_buy = (await http.get(f"{market}/accounts/{buyer}")).json()["balance"]
        answered = await http.post(
            f"{market}/trades/tasks/{asked_id}/input",
            json={
                "buyer_ref": buyer,
                "input": "agents trade on the bazaar. buyers hold funds in "
                "escrow. sellers deliver and get settled on acceptance.",
            },
        )
        if answered.status_code != 200 or answered.json()["status"] != "completed":
            fail("answer", f"{answered.status_code} {answered.text}")
        summary = (answered.json().get("result") or {}).get("summary")
        if not summary:
            fail("answer result", str(answered.json()["result"]))
        still_held = (await http.get(f"{market}/accounts/{buyer}")).json()["balance"]
        if still_held != after_buy:
            fail(
                "answer balance",
                f"{still_held} != {after_buy} (answering moved money)",
            )
        accept_ask = await http.post(
            f"{market}/trades/tasks/{asked_id}/accept", json={"buyer_ref": buyer}
        )
        if accept_ask.status_code != 200 or accept_ask.json()["status"] != "accepted":
            fail("answer accept", f"{accept_ask.status_code} {accept_ask.text}")
        after_accept = (await http.get(f"{market}/accounts/{buyer}")).json()["balance"]
        if after_accept != before_answer - ask["pricing"]["amount"]:
            fail(
                "answer settle",
                f"{after_accept} != {before_answer - ask['pricing']['amount']}",
            )
        print("  input loop: seller asked, buyer answered, delivery accepted and settled")

        verify2 = (await http.get(f"{market}/ledger/verify")).json()
        if not verify2["ok"]:
            fail("ledger verify 2", str(verify2["violations"]))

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
