"""Autonomous buyer agent: shops inside a pre-authorized budget, no human.

Narrative (the v0.2 story):
  buyer pre-authorizes a budget (limits + grant token, handed to this agent)
  -> agent buys calls within it -> agent delegates a task -> the market
  auto-accepts the deliverable and settles -> one over-limit attempt is
  refused -> ledger still verifies.

The agent never sees the buyer's seed funds and can never exceed the budget:
every purchase passes the market's per-trade and total-capacity gates.

Usage:
    uv run python -m bazaar_agents.buyer_auto --market http://127.0.0.1:8000 \
        [--budget-total 20] [--json]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid

import httpx

from bazaar_agents.identity import bearer, fresh_ref, register_buyer

DEFAULT_CALL_INPUT = "autonomous agents shop within pre-authorized budgets"
DEFAULT_TASK_INPUT = (
    "A buyer authorizes a budget once. Their agent then compares prices, buys "
    "calls, delegates tasks, and accepts deliveries — all inside the limit. "
    "The ledger settles every trade, and an over-budget purchase is refused."
)


def _fail(step: str, resp: httpx.Response) -> None:
    raise SystemExit(f"[auto-buyer] {step} failed: HTTP {resp.status_code} {resp.text}")


async def run(
    market: str, budget_total: int, as_json: bool, buyer: str | None = None
) -> dict:
    steps: list[str] = []
    buyer = buyer or fresh_ref("auto")

    async def err_code(resp: httpx.Response) -> str:
        try:
            return resp.json()["error"]["code"]
        except (ValueError, KeyError):
            return f"HTTP {resp.status_code}"

    try:
        async with httpx.AsyncClient(timeout=20.0) as plain:
            token = await register_buyer(plain, market, buyer)
    except httpx.HTTPError as exc:
        raise SystemExit(f"[auto-buyer] market unreachable: {exc}") from exc
    steps.append(f"buyer '{buyer}' registered (claimed identity, API token held)")

    async with httpx.AsyncClient(timeout=20.0, headers=bearer(token)) as http:
        listings = (await http.get(f"{market}/listings", params={"sort": "price_asc"})).json()
        per_call = [v for v in listings["items"] if v["pricing"]["model"] == "per_call"]
        per_task = [v for v in listings["items"] if v["pricing"]["model"] == "per_task"]
        if not per_call or not per_task:
            raise SystemExit("[auto-buyer] market needs per_call and per_task listings")
        call_target, task_target = per_call[0], per_task[0]
        call_price = call_target["pricing"]["amount"]
        task_price = task_target["pricing"]["amount"]

        # 1. Pre-authorize: any listing, capped per trade and in total,
        #    deliverables auto-accepted. The grant token is the agent's key.
        grant = await http.post(
            f"{market}/budgets",
            json={
                "buyer_ref": buyer,
                "listing_id": None,
                "per_trade_limit": task_price,
                "total_limit": budget_total,
                "auto_accept": True,
            },
        )
        if grant.status_code != 201:
            _fail("budget create", grant)
        budget = grant.json()
        token = budget["grant_token"]
        budget_id = budget["id"]
        steps.append(
            f"budget authorized: {budget_total} BAZ total, "
            f"{budget['per_trade_limit']} BAZ per trade, auto-accept on"
        )

        # 2. Autonomous calls: buy twice inside the budget.
        bought_calls = 0
        for i in range(2):
            trade = await http.post(
                f"{market}/budgets/{budget_id}/buy",
                json={
                    "grant_token": token,
                    "listing_id": call_target["id"],
                    "input": f"{DEFAULT_CALL_INPUT} (pass {i + 1})",
                },
            )
            if trade.status_code != 201:
                _fail(f"call purchase {i + 1}", trade)
            assert trade.json()["status"] == "succeeded"
            bought_calls += 1
            steps.append(
                f"call #{bought_calls} on {call_target['agent_name']} bought and "
                f"settled ({call_price} BAZ)"
            )

        # 3. Autonomous task: delegate, poll, watch the market auto-accept.
        task = await http.post(
            f"{market}/budgets/{budget_id}/buy",
            json={
                "grant_token": token,
                "listing_id": task_target["id"],
                "input": DEFAULT_TASK_INPUT,
            },
        )
        if task.status_code != 201:
            _fail("task purchase", task)
        trade_id = task.json()["id"]
        steps.append(
            f"task delegated to {task_target['agent_name']} ({task_price} BAZ held)"
        )

        status = task.json()["status"]
        for _ in range(30):
            if status in ("completed", "accepted", "rejected"):
                break
            await asyncio.sleep(0.5)
            poll = await http.post(f"{market}/trades/tasks/{trade_id}/poll")
            if poll.status_code != 200:
                _fail("task poll", poll)
            status = poll.json()["status"]
        if status != "accepted":
            raise SystemExit(
                f"[auto-buyer] expected auto-accept, got status={status}"
            )
        steps.append(
            "deliverable auto-accepted under the budget — escrow settled, "
            "no human in the loop"
        )

        # 4. The budget is (near) exhausted; the next purchase must be refused.
        detail = (await http.get(f"{market}/budgets/{budget_id}")).json()
        over = await http.post(
            f"{market}/budgets/{budget_id}/buy",
            json={
                "grant_token": token,
                "listing_id": call_target["id"],
                "input": "one purchase too many",
            },
        )
        if over.status_code == 422:
            steps.append(
                f"over-budget purchase refused ({await err_code(over)}): "
                f"{detail['remaining_baz']} BAZ capacity left, price {call_price} BAZ"
            )
        else:
            # Budget still had room (caller passed a large --budget-total).
            steps.append(
                f"note: budget still had {detail['remaining_baz']} BAZ capacity; "
                "extra purchase went through"
            )

        # 5. A forged grant token must never spend the buyer's money.
        forged = await http.post(
            f"{market}/budgets/{budget_id}/buy",
            json={"grant_token": "forged", "listing_id": call_target["id"], "input": "x"},
        )
        if forged.status_code != 403:
            _fail("forged token should be rejected", forged)
        steps.append("forged grant token rejected (403) — pre-authorization is gated")

        final = (await http.get(f"{market}/budgets/{budget_id}")).json()
        verify = (await http.get(f"{market}/ledger/verify")).json()
        if not verify["ok"]:
            raise SystemExit(f"[auto-buyer] ledger verification failed: {verify}")
        steps.append("ledger integrity OK after the autonomous run")

        return {
            "budget": final,
            "buyer_balance_baz": (
                await http.get(f"{market}/accounts/{buyer}")
            ).json()["balance"],
            "ledger_verify": verify,
            "steps": steps,
        }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the autonomous in-budget buying agent"
    )
    parser.add_argument("--market", required=True)
    parser.add_argument(
        "--budget-total",
        type=int,
        default=10,
        help="total BAZ the buyer pre-authorizes (default 10: enough for the "
        "demo purchases, not for one more)",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--buyer", help="buyer ref (default: a fresh registered identity per run)")
    args = parser.parse_args()

    report = asyncio.run(
        run(args.market.rstrip("/"), args.budget_total, args.json, args.buyer)
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        run_id = uuid.uuid4().hex[:8]
        print(f"=== a2a-bazaar autonomous buyer {run_id} ===")
        for step in report["steps"]:
            print(f"  {step}")
        b = report["budget"]
        print(
            f"  budget: {b['spent_baz']}/{b['total_limit']} BAZ spent, "
            f"{b['remaining_baz']} remaining (status {b['status']})"
        )
        print(f"  buyer balance: {report['buyer_balance_baz']} BAZ")
    ok = report["ledger_verify"]["ok"]
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
