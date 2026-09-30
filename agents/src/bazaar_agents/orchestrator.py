"""Buyer-side orchestrating agent: runs a multi-seller pipeline inside a budget.

The orchestrator is a BUYER. It never bypasses the market: every step is a
normal trade purchased under a freshly pre-authorized budget (grant token),
so per-trade caps, total capacity, holds, auto/manual acceptance, settlement
and refunds all behave exactly as they do for any other buyer. What it adds
is chaining — step N's input may reference step M's output (`$M.path`), the
sellers are discovered per step (by listing id, skill, or cheapest query
match), and the run stops at the first failure with already-refunded money.

Usage:
    uv run python -m bazaar_agents.orchestrator --market http://127.0.0.1:8000 --demo
    uv run python -m bazaar_agents.orchestrator --market … --plan pipeline.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from dataclasses import replace

import httpx

from bazaar_agents.identity import bearer, fresh_ref, register_buyer
from bazaar_agents.planner import (
    DEMO_PLAN,
    Plan,
    PlanError,
    parse_plan,
    render_input,
    resolve_listing,
)

POLL_ROUNDS = 120  # x POLL_INTERVAL = 60s: slow sellers (e.g. LLM-backed)
POLL_INTERVAL = 0.5


def _fail(step: str, detail: str) -> SystemExit:
    return SystemExit(f"[orchestrator] {step} failed: {detail}")


async def _drive_trade(
    http: httpx.AsyncClient, market: str, trade: dict
) -> dict:
    """Advance a purchased trade toward a terminal state, fail-soft.

    Polling or acceptance hiccups never abort the whole run: the trade is
    returned in its last known state and the step loop reports it as a
    stopped pipeline (money-wise the market's own gates keep things honest).
    """
    if trade["kind"] == "call":
        return trade
    status = trade["status"]
    exhausted_budget = True  # did we genuinely give up waiting (vs. a verdict)?
    for _ in range(POLL_ROUNDS):
        if status in ("accepted", "rejected", "failed", "canceled", "completed"):
            exhausted_budget = False
            break
        await asyncio.sleep(POLL_INTERVAL)
        try:
            resp = await http.post(f"{market}/trades/tasks/{trade['id']}/poll")
        except httpx.HTTPError:
            # Transport hiccup, not a verdict on the task — leave it to the
            # market's own TTL net rather than canceling on a maybe-blip.
            exhausted_budget = False
            break
        if resp.status_code == 200:
            status = resp.json()["status"]
    if status == "completed":
        # Budget had auto_accept=False: the buyer's agent accepts by hand.
        try:
            resp = await http.post(
                f"{market}/trades/tasks/{trade['id']}/accept",
                json={"buyer_ref": trade["buyer_ref"], "note": "orchestrator accepted"},
            )
            if resp.status_code == 200:
                status = resp.json()["status"]
        except httpx.HTTPError:
            pass  # report the step as stuck-at-completed instead of crashing
    elif exhausted_budget and status in ("submitted", "working"):
        # Gave up waiting: cancel so the escrow refund + budget-capacity
        # release happen now instead of stranding until the market TTL.
        try:
            resp = await http.post(
                f"{market}/trades/tasks/{trade['id']}/cancel",
                json={
                    "buyer_ref": trade["buyer_ref"],
                    "reason": "orchestrator gave up waiting",
                },
            )
            if resp.status_code == 200:
                status = resp.json()["status"]
        except httpx.HTTPError:
            pass  # the market's TTL net still catches it later
    try:
        final = await http.get(f"{market}/trades/{trade['id']}")
        return final.json()
    except httpx.HTTPError:
        return {**trade, "status": status}


async def run(market: str, plan: Plan, as_json: bool) -> dict:
    steps_log: list[dict] = []
    narrative: list[str] = []

    try:
        async with httpx.AsyncClient(timeout=20.0) as plain:
            token = await register_buyer(plain, market, plan.buyer_ref)
    except httpx.HTTPError as exc:
        raise SystemExit(f"[orchestrator] market unreachable: {exc}") from exc
    narrative.append(f"buyer '{plan.buyer_ref}' registered (claimed identity)")

    async with httpx.AsyncClient(timeout=20.0, headers=bearer(token)) as http:
        listings_resp = await http.get(
            f"{market}/listings", params={"sort": "price_asc"}
        )
        listings = listings_resp.json()["items"]

        grant = await http.post(
            f"{market}/budgets",
            json={
                "buyer_ref": plan.buyer_ref,
                "listing_id": None,
                "per_trade_limit": plan.per_trade_limit,
                "total_limit": plan.total_limit,
                "auto_accept": plan.auto_accept,
            },
        )
        if grant.status_code != 201:
            raise _fail("budget create", f"{grant.status_code} {grant.text}")
        budget = grant.json()
        narrative.append(
            f"budget authorized: {plan.total_limit} BAZ total, "
            f"{plan.per_trade_limit} BAZ per trade for {len(plan.steps)} steps"
        )

        results: list[object] = []
        for index, step in enumerate(plan.steps):
            listing = resolve_listing(step, listings)
            if listing is None:
                detail = "no matching listing"
                steps_log.append(
                    {"step": index, "use": step.use.describe(), "error": detail}
                )
                narrative.append(
                    f"step {index}: no seller matches {step.use.describe()} — stopping"
                )
                break
            try:
                payload = render_input(step.input, results)
            except PlanError as exc:
                steps_log.append({"step": index, "use": step.use.describe(), "error": str(exc)})
                narrative.append(f"step {index}: {exc} — stopping")
                break

            buy = await http.post(
                f"{market}/budgets/{budget['id']}/buy",
                json={
                    "grant_token": budget["grant_token"],
                    "listing_id": listing["id"],
                    "input": payload,
                },
            )
            if buy.status_code != 201:
                detail = f"{buy.status_code} {buy.text}"
                steps_log.append({"step": index, "use": step.use.describe(), "error": detail})
                narrative.append(
                    f"step {index}: purchase from {listing['agent_name']} refused — {detail}"
                )
                break

            trade = await _drive_trade(http, market, buy.json())
            ok = trade["status"] in ("succeeded", "accepted")
            steps_log.append(
                {
                    "step": index,
                    "use": step.use.describe(),
                    "seller": listing["agent_name"],
                    "price_baz": trade["price_amount"],
                    "trade_id": trade["id"],
                    "status": trade["status"],
                    "result": trade["result"],
                    "a2a_events": trade.get("a2a_events", []),
                }
            )
            if not ok:
                narrative.append(
                    f"step {index}: {listing['agent_name']} ended "
                    f"{trade['status']} (refunded) — stopping the pipeline"
                )
                break
            narrative.append(
                f"step {index}: {listing['agent_name']} delivered for "
                f"{trade['price_amount']} BAZ -> {trade['status']}"
            )
            results.append(trade["result"])

        final_budget = (await http.get(f"{market}/budgets/{budget['id']}")).json()
        verify = (await http.get(f"{market}/ledger/verify")).json()
        balance = (
            await http.get(f"{market}/accounts/{plan.buyer_ref}")
        ).json()["balance"]
        return {
            "steps": steps_log,
            "budget": final_budget,
            "buyer_balance_baz": balance,
            "ledger_verify": verify,
            "narrative": narrative,
            "completed": len(steps_log) == len(plan.steps)
            and all(s.get("status") in ("succeeded", "accepted") for s in steps_log),
        }


def _load_plan(path: str) -> Plan:
    with open(path, encoding="utf-8") as handle:
        return parse_plan(json.load(handle))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run a buyer-side multi-seller pipeline inside a budget"
    )
    parser.add_argument("--market", required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true", help="built-in 3-step plan")
    source.add_argument("--plan", help="path to a plan JSON file")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args()

    try:
        plan = _load_plan(args.plan) if args.plan else parse_plan(DEMO_PLAN)
    except (OSError, ValueError, PlanError) as exc:
        raise SystemExit(f"[orchestrator] bad plan: {exc}") from exc
    if args.demo:
        # The built-in demo claims a FRESH identity per run so it stays
        # re-runnable against a long-lived market.
        plan = replace(plan, buyer_ref=fresh_ref("orch"))

    report = asyncio.run(run(args.market.rstrip("/"), plan, args.json))
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    else:
        run_id = uuid.uuid4().hex[:8]
        print(f"=== a2a-bazaar orchestrator {run_id} ===")
        for line in report["narrative"]:
            print(f"  {line}")
        b = report["budget"]
        print(
            f"  budget: {b['spent_baz']}/{b['total_limit']} BAZ spent, "
            f"{b['remaining_baz']} remaining"
        )
        print(f"  buyer balance: {report['buyer_balance_baz']} BAZ")
        print(f"  pipeline: {'COMPLETE' if report['completed'] else 'STOPPED EARLY'}")
    ok = report["ledger_verify"]["ok"]
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
