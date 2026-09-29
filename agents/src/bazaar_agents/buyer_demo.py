"""Demo buyer agent: walks the full a2a-bazaar trade loop via the market API.

Narrative (mirrors the README story):
  discover -> compare prices -> instant call -> async task (poll) -> accept
  -> settle, then print the ledger and verify integrity.

Usage:
    uv run python -m bazaar_agents.buyer_demo --market http://127.0.0.1:8000 \
        [--call-input '...'] [--task-input '...'] [--json]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid

import httpx

from bazaar_agents.identity import bearer, fresh_ref, register_buyer

DEFAULT_CALL_INPUT = "The a2a bazaar lets agents do business with each other."
DEFAULT_TASK_INPUT = (
    "Agents list their capabilities on the market. Buyers discover them and compare "
    "prices. A trade freezes the funds in escrow. The seller delivers the work. "
    "The buyer accepts, and the ledger settles the payment."
)


def _fail(step: str, resp: httpx.Response) -> None:
    raise SystemExit(f"[buyer] {step} failed: HTTP {resp.status_code} {resp.text}")


async def run(
    market: str, call_input: str, task_input: str, as_json: bool, buyer: str | None = None
) -> dict:
    steps: list[str] = []
    buyer = buyer or fresh_ref("demo")
    try:
        async with httpx.AsyncClient(timeout=15.0) as plain:
            # Claim a fresh identity so every run exercises the market's authn path.
            token = await register_buyer(plain, market, buyer)
    except httpx.HTTPError as exc:
        raise SystemExit(f"[buyer] market unreachable: {exc}") from exc
    steps.append(f"registered buyer '{buyer}' (claimed, API token held)")
    async with httpx.AsyncClient(timeout=15.0, headers=bearer(token)) as http:
        health = await http.get(f"{market}/healthz")
        if health.status_code != 200:
            _fail("healthz", health)
        steps.append("market healthy")

        listing_resp = await http.get(f"{market}/listings", params={"sort": "price_asc"})
        listings = listing_resp.json()
        per_call = [v for v in listings["items"] if v["pricing"]["model"] == "per_call"]
        per_task = [v for v in listings["items"] if v["pricing"]["model"] == "per_task"]
        if not per_call or not per_task:
            raise SystemExit("[buyer] market needs at least one per_call and one per_task listing")
        cheapest_call, cheapest_task = per_call[0], per_task[0]
        steps.append(
            f"discovered {listings['total']} listings; cheapest per_call="
            f"{cheapest_call['agent_name']} ({cheapest_call['pricing']['amount']} BAZ), "
            f"per_task={cheapest_task['agent_name']} ({cheapest_task['pricing']['amount']} BAZ)"
        )

        call = await http.post(
            f"{market}/trades/calls",
            json={
                "listing_id": cheapest_call["id"],
                "buyer_ref": buyer,
                "input": call_input,
            },
        )
        if call.status_code != 201:
            _fail("instant call", call)
        call_body = call.json()
        if call_body["status"] != "succeeded":
            raise SystemExit(f"[buyer] instant call did not succeed: {call_body}")
        steps.append(f"instant call on {cheapest_call['agent_name']} succeeded -> settled")

        task = await http.post(
            f"{market}/trades/tasks",
            json={
                "listing_id": cheapest_task["id"],
                "buyer_ref": buyer,
                "input": task_input,
            },
        )
        if task.status_code != 201:
            _fail("task create", task)
        task_id = task.json()["id"]
        steps.append(f"async task on {cheapest_task['agent_name']} submitted (funds held)")

        status = task.json()["status"]
        for _ in range(30):
            if status in ("completed", "accepted", "rejected"):
                break
            await asyncio.sleep(0.5)
            poll = await http.post(f"{market}/trades/tasks/{task_id}/poll")
            if poll.status_code != 200:
                _fail("task poll", poll)
            status = poll.json()["status"]
        if status != "completed":
            raise SystemExit(f"[buyer] task never completed (status={status})")
        steps.append("seller delivered; task completed")

        accept = await http.post(
            f"{market}/trades/tasks/{task_id}/accept",
            json={"buyer_ref": buyer, "note": "demo acceptance"},
        )
        if accept.status_code != 200:
            _fail("accept", accept)
        steps.append("buyer accepted -> escrow settled to seller")

        balance = (await http.get(f"{market}/accounts/{buyer}")).json()["balance"]
        ledger = (await http.get(f"{market}/ledger")).json()
        verify = (await http.get(f"{market}/ledger/verify")).json()
        if not verify["ok"]:
            raise SystemExit(f"[buyer] ledger verification failed: {verify}")

        report = {
            "call_trade": {"id": call_body["id"], "result": call_body["result"]},
            "task_trade": {"id": task_id, "result": accept.json()["result"]},
            "buyer_balance_baz": balance,
            "ledger_entries": [
                f"#{e['seq']} {e['entry_type']} {e['amount']} {e['debit']} -> {e['credit']}"
                for e in ledger["items"]
            ],
            "ledger_verify": verify,
            "steps": steps,
        }
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the a2a-bazaar demo buyer loop")
    parser.add_argument("--market", required=True)
    parser.add_argument("--call-input", default=DEFAULT_CALL_INPUT)
    parser.add_argument("--task-input", default=DEFAULT_TASK_INPUT)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--buyer", help="buyer ref (default: a fresh registered identity per run)")
    args = parser.parse_args()

    report = asyncio.run(
        run(args.market.rstrip("/"), args.call_input, args.task_input, args.json, args.buyer)
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        run_id = uuid.uuid4().hex[:8]
        print(f"=== a2a-bazaar demo run {run_id} ===")
        for step in report["steps"]:
            print(f"  {step}")
        print(f"  buyer balance: {report['buyer_balance_baz']} BAZ")
        for entry in report["ledger_entries"]:
            print(f"    {entry}")
        print(f"  ledger verify: {'OK' if report['ledger_verify']['ok'] else 'VIOLATIONS'}")
    ok = report["ledger_verify"]["ok"]
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
