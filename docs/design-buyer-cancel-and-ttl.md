# Design: buyer cancel + TTL escape for stuck task trades

Status: researched & specified, NOT yet implemented (handoff for the next session)
Date: 2026-09-29 · Owner: next session ("开工" with this doc)
Problem ref: sandbox finding #5 — funds can strand in escrow forever

## 1. The problem (verified live in the container sandbox)

A task trade parked in `working` (e.g. seller hung, or its terminal push never
arrives because the webhook is unreachable) has **no buyer-side exit**:

- `POST /trades/tasks/{id}/cancel` → 404 (no such endpoint)
- `POST /trades/tasks/{id}/reject` → 409 (`reject` requires `completed`)
- escrowed BAZ stays frozen indefinitely; ledger integrity stays "OK" while
  the buyer's money is unusable.

Repro (from the sandbox, still valid): list a seller started with
`--task-delay-ms 30000`, buy a task (parks at the 15s hard wall as `working`),
wait — the terminal push only arrives if `MARKET_PUBLIC_URL` is reachable from
the seller; kill the seller and nothing ever arrives. `reject` → 409.

## 2. Research findings

### 2.1 A2A protocol support is complete on both sides (verified in a2a-sdk 1.1.5)

- Client: `client.cancel_task(CancelTaskRequest(id=...))` exists
  (`a2a/client/base_client.py:177`, JSONRPC transport `:150`, REST binding
  `POST /tasks/{id}:cancel`).
- Server: `DefaultRequestHandlerV2.on_cancel_task` → `ActiveTaskRegistry` →
  `active_task.cancel()` (`active_task.py:711`).
- Crucial detail: for a **no-op `executor.cancel`** (our `SkillExecutor.cancel`
  returns None), the SDK *still* closes the task out as `CANCELED` —
  `active_task.py` comment: "A cleanup-only executor.cancel() may not write a
  terminal state … Close it out as CANCELED so a caller that cancelled is
  never left polling a live task." It also cancels the producer task, which
  **interrupts our sellers mid-`asyncio.sleep(delay)`** — a hung scripted
  seller genuinely stops and never pushes afterwards.
- If the seller is dead/unreachable, `cancel_task` raises — the market must
  treat the remote call as **best-effort**: money state is the MARKET's state.

### 2.2 Marketplace precedents

| System | Mechanism | Takeaway for us |
|---|---|---|
| Amazon MTurk | auto-**approve** deadline (default 3d) after delivery | Inverse of our need; we protect the buyer, not the worker's payment |
| Stripe Connect / escrow | dispute window + manual release/refund | Explicit party action + deadline; deadline path ends in REFUND |
| Temporal / workflow engines | per-activity timeouts → compensation | Timeouts trigger a compensating transaction (refund), never silence |
| eBay / Taobao order flow | buyer cancel while not shipped; auto-timeout refund if seller never ships | **Both** interactive cancel AND TTL refund — the shape we copy |

Unanimous pattern: interactive cancel (immediate, party-initiated) **plus** an
automatic deadline that ends in refund. Nobody auto-pays on timeout.

### 2.3 Options considered

- **A. Buyer cancel endpoint** — interactive, honest, protocol-native. Chosen.
- **B. TTL lazy expiry on read** — no background threads, TestClient-friendly;
  a trade only frees when *someone* reads it (playground polls every 2.5s, so
  it surfaces fast in practice). Chosen as the safety net.
- **C. Background sweeper (FastAPI lifespan task)** — more moving parts,
  awkward with TestClient; rejected for a reference implementation.
- **D. MTurk-style TTL auto-ACCEPT of `completed` trades** — pays for work the
  buyer never adjudicated; contradicts "settle only after acceptance".
  Rejected; `completed` trades keep waiting for explicit accept/reject
  (documented trade-off).

## 3. Recommended design: A + B

New terminal trade state `canceled`, reachable from `submitted`/`working`,
always ending in **refund** (escrow → buyer) and budget-capacity release.

### 3.1 State machine & money

```
submitted ──┬──> working ──┬──> completed ──> accepted | rejected
            │             │
            └─────────────┴──> canceled   (terminal, refund)
```

- `TASK_STATUSES += "canceled"`; `TASK_TRANSITIONS`: `submitted → canceled`,
  `working → canceled`; `canceled: set()` (terminal).
- `_refund` gate: allow `status in ("rejected", "failed", "canceled")`.
- `verify_ledger`: add `canceled` to the terminal-status set that must have
  zero escrow residue.
- `budget_committed_baz` released-statuses: add `canceled` (capacity back).
- Cancel reason: **reuse `reject_reason`** (prefix `canceled: …` in the UI by
  status) — avoids a new column + migration; TradeView shape unchanged.
- `completed` trades are NOT cancelable (delivery happened; accept/reject is
  the adjudication path). Calls are never cancelable (already terminal).

### 3.2 Market API

`POST /trades/tasks/{trade_id}/cancel` body `{"buyer_ref": ..., "reason": ...}`

- Route guards by the trade's owner (`guard_buyer`, like accept/reject).
- Service `cancel_task(session, trade_id, request, connector, *, now)`:
  1. kind/`_require_buyer`/non-terminal checks (`409 invalid_transition`
     for `completed`/terminal);
  2. **best-effort** `connector.cancel_task(endpoint, seller_task_id)` when a
     seller task id exists (errors swallowed, outcome recorded in the event
     trace as `a2a:cancel-sent` / `a2a:cancel-failed(<err>)`);
  3. `_transition → canceled`; `reject_reason = reason or "buyer canceled"`;
     `_refund(memo="buyer canceled task")`; event `buyer:canceled`.
- Push arriving after cancel → existing terminal guard answers `409`
  (already implemented). Cancel racing completion: single-process request
  handling serializes them; the loser gets `409`.

### 3.3 TTL lazy expiry (safety net)

- Setting `task_ttl_seconds: int = 300` (env `MARKET_TASK_TTL_SECONDS`,
  `0` disables). Applies to `submitted`/`working` trades only, measured from
  `updated_at`.
- `service._expire_stale(session, trade, *, now)` — called at the top of
  `get_trade`, `list_trades` (per item), `poll_task`,
  `apply_push_notification`. Getter side effects are deliberate (documented
  in-code): no scheduler, works under TestClient.
- Expiry path: transition `→ canceled`, `reject_reason = "ttl:expired"`,
  refund, event `ttl:expired`.
- Playground refresh loop (2.5s) makes stranding visible-fast in demos.

### 3.4 Invoker port

`TaskConnector` protocol += `cancel_task(endpoint_url, a2a_task_id) ->
SellerTaskSnapshot`. `A2AConnector`: `client.cancel_task(CancelTaskRequest(
id=a2a_task_id))` under the existing `_run`/wait_for wall; ANY exception →
`SellerTaskSnapshot(state="CANCELED", error=f"a2a error: {exc}")` (best-effort
semantics: the market cancels locally regardless). `FakeInvoker.cancel_calls`
list for test assertions (default snapshot CANCELED).

### 3.5 Sellers

No changes required — SDK closes the task as CANCELED even for a no-op
executor cancel, and interrupts producers sleeping in `--task-delay-ms`.
(If the seller already completed, its late push hits the terminal guard: 409.)

### 3.6 Playground

- `Cancel & refund` button on `submitted`/`working` task trades (same guard
  UX as accept/reject); api.ts `cancel(tradeId, buyer)`.
- Optional: show `canceled` status label (bad tone) + reason.

### 3.7 Optional polish (nice, not required)

- `orchestrator._drive_trade`: on give-up (poll budget exhausted / stuck),
  call cancel so pipelines never strand escrow.
- smoke: with a hung seller (`--task-delay-ms 60000` service in the smoke
  profile only) assert cancel → refund.

## 4. Implementation checklist (files in order)

1. `market/src/market/trading/models.py` — statuses/transitions.
2. `market/src/market/trading/invoker.py` — protocol + FakeInvoker.
3. `market/src/market/trading/a2a_connector.py` — `cancel_task`.
4. `market/src/market/trading/service.py` — refund gate, `cancel_task`,
   `_expire_stale`, hooks in get/list/poll/push, budget released set
   (in `budget_committed_baz`), `__all__`.
5. `market/src/market/trading/schemas.py` — `CancelRequest`.
6. `market/src/market/trading/routes.py` — POST …/cancel (+ guard).
7. `market/src/market/trading/ledger.py` — verify terminal set.
8. `market/src/market/config.py` — `task_ttl_seconds` + env.
9. Tests `market/tests/test_cancel_and_ttl.py`:
   transitions (submitted/working→canceled; completed→409), refund+escrow-zero,
   budget capacity release, best-effort remote cancel (FakeInvoker assertion;
   dead-seller path = cancel_result with error still cancels locally),
   push-after-cancel 409, TTL expiry via `updated_at` manipulation / short
   setting, TTL disabled at 0, claimed-buyer cancel guard 401/403,
   `verify_ledger` includes canceled trades clean.
10. Playground: button + api + types (`"canceled"` TradeStatus).
11. Docs: README/README.zh-CN "Cancellation & TTL" subsection; CHANGELOG.
12. Versions → 0.6.0; `make test`; live verification (below); CI green.

## 5. Acceptance / live verification plan (reuse sandbox techniques)

1. **Cancel:** containerized market (remember: `MARKET_PORT=8100`, 8000 may be
   taken), host seller `--task-delay-ms 30000 --public-url
   http://host.docker.internal:<port>/`, buy → parks `working` at 15s →
   `POST …/cancel` → 200 `canceled`, balance restored, `verify` OK, seller
   process actually stops pushing.
2. **Dead-seller cancel:** kill seller after parking → cancel → 200, refund
   (remote cancel error swallowed, event trace shows `a2a:cancel-failed`).
3. **TTL:** `MARKET_TASK_TTL_SECONDS=5`, buy from hung seller, do NOT touch
   for 6+s, then GET trade → `canceled` / `ttl:expired`, refund, ledger OK.
4. **Auth:** claimed buyer cancel without token → 401; wrong buyer → 403.
5. CI (incl. both compose smokes) green on push.
