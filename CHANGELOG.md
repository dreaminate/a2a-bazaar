# Changelog

## v0.6.3 (2026-09-30)

Durable responses + deterministic smoke CI (both found via CI-flake triage
after three intermittent `compose smoke (postgres)` failures).

- **Durability contract fixed:** responses now imply their writes are
  committed. A FastAPI yield-dependency commits only AFTER the response is
  sent, so a fast client could act on a 201 whose row was not yet durable —
  observed live as `buyer auth: missing token: expected 401, got 201`
  (register → immediate probe read a pre-commit snapshot). New
  `DurableSessionMiddleware` owns one session per request and commits before
  the response leaves the server; `get_session` dependencies (trading and
  registry) now hand out that session. Handled errors still commit what the
  request wrote; escaping exceptions roll back — identical semantics,
  correct side of the response.
- **Smoke CI no longer races itself:** the workflow now starts the whole
  stack INCLUDING the smoke-profile fixtures up front
  (`up --build -d market seeder seller-hung seller-ask seeder-fixtures`) and
  runs the smoke with `run --build --rm --no-deps` — a bare `compose run`
  recreates the running dependencies mid-assertions (observed: market
  recreated under the smoke), and `--build` keeps the smoke image from ever
  going stale against the code under test.

## v0.6.2 (2026-09-30)

The INPUT_REQUIRED answer channel: buyers can now feed the seller the input
it asked for, closing the loop that v0.6.1 opened (until now the only exits
from an input_required trade were cancel and the TTL net).

- `TaskConnector.resume_task` sends an A2A `message/send` bound to the
  existing seller task id — same stream/wall semantics as `start_task`.
- `POST /trades/tasks/{trade_id}/input` (owner-guarded like accept/reject):
  only `input_required` trades are answerable (`409` otherwise). The trade
  eagerly moves `input_required → working` and the returned snapshot
  mirrors through the standard core: COMPLETED settles via the usual
  acceptance gates, INPUT_REQUIRED parks again, a genuine seller failure
  surfaces as a rejectable deliverable.
- Failure discipline: a transport failure (`a2a:answer-failed`) or a
  timeout with a webhook (`a2a:timeout-parked`) NEVER fails the trade —
  the answer may not have landed, so the trade stays answerable, and
  cancel/TTL remain available.
- Playground: answer box on input_required trades ("Send answer");
  README state-machine wording updated.
- Compose smoke covers the full answer loop: the smoke-profile-only
  `ask-summarizer` seller (new `--ask-input` executor mode) parks its
  task in INPUT_REQUIRED on the first execute and delivers on the
  buyer's resumed message; the smoke buys it, asserts the park, answers
  via `/input`, accepts and settles. Fixture listings are excluded from
  the smoke's per_task selection.

## v0.6.1 (2026-09-30)

INPUT_REQUIRED mirroring: A2A's ask-for-input task state is now a real,
reversible part of the market state machine (it was declared-but-unreachable
before v0.6.0 removed it; v0.6.1 brings it back properly).

- `_mirror_seller_state` maps `INPUT_REQUIRED` verbatim: `working →
  input_required` (and `submitted → working → input_required` on the first
  event). A later `WORKING` resumes (`input_required → working`), and the
  seller finishing on its own lands via the new `input_required →
  completed` edge (covers poll snapshots that skip the intermediate
  WORKING, and seller-side CANCELED/FAILED surfacing as rejectable
  deliverables). Duplicate INPUT_REQUIRED pushes are idempotent.
- The parked trade is cancelable (remote A2A cancel + refund, like
  submitted/working) and TTL-covered — the market cannot answer the seller
  programmatically yet, so cancel/TTL are the escapes. Accept/reject stay
  refused (`409`) until delivery.
- Playground: `input_required` status chip ("seller needs input · funds
  held") with poll + cancel buttons.
- Also in this release window: self-review fix — the cancel endpoint's
  terminal gate now precedes the remote A2A cancel (a 409 for a
  delivered/decided trade no longer pings the seller); dead status
  declarations cleaned up (`TERMINAL_STATUSES` wired into
  `verify_ledger`, transition-table consistency test added).

## v0.6.0 (2026-09-30)

Buyer cancel + TTL escape for stuck task trades (sandbox finding #5:
funds could strand in escrow forever). Marketplace precedents (MTurk /
Stripe / Temporal / eBay) converge on interactive cancel PLUS a deadline
that ends in refund — never auto-pay; that is the shape shipped here.

- New terminal task state `canceled`, reachable from `submitted`/`working`,
  always ending in **refund** (escrow → buyer) and budget-capacity release.
  `completed` trades are not cancelable — accept/reject stays the
  adjudication path. No new column: the reason reuses `reject_reason`
  (`"buyer canceled"` / `"ttl:expired"`).
- `POST /trades/tasks/{trade_id}/cancel` (owner-guarded like accept/reject):
  transitions, refunds, and records `buyer:canceled` plus the remote-cancel
  outcome (`a2a:cancel-sent` / `a2a:cancel-failed(…)`) in the event trace.
- Best-effort remote cancel: `TaskConnector.cancel_task` → A2A
  `CancelTaskRequest`; ANY exception reports a CANCELED snapshot with the
  error recorded — the market cancels its own money state regardless. The
  a2a-sdk server closes the seller task as CANCELED and interrupts producers
  sleeping in `--task-delay-ms`.
- TTL safety net: `MARKET_TASK_TTL_SECONDS` (default 300, 0 disables) —
  reads of `submitted`/`working` trades (get/list/poll/push) lazily expire
  trades whose `updated_at` is older than the TTL: `canceled`, full refund,
  `ttl:expired` reason. Lazy-on-read is deliberate (no scheduler; works
  under TestClient; the playground's 2.5s refresh surfaces it fast).
- Race discipline: late pushes/polls into a canceled trade answer `409`;
  when the TTL wins against a late push, the push is dropped and the refund
  commits with that response (never 409-and-rollback).
- `verify_ledger` now includes `canceled` in its zero-escrow-residue
  terminal set; `budget_committed_baz` releases canceled trades' capacity.
- Orchestrating buyer agent cancels on give-up (poll budget exhausted, not
  transient transport errors), so pipelines never strand escrow.
- Compose smoke asserts the escape end to end: a smoke-profile-only
  `hung-summarizer` seller (`--task-delay-ms 60000`) parks its trade at the
  market's seller timeout, the smoke cancels it, and asserts
  `a2a:cancel-sent` (remote cancel delivered) plus the buyer's refund.
  Playground: "Cancel & refund" button on submitted/working task trades,
  `canceled · refunded` status with reason line.
- **Fixed (pre-existing, found live):** the connector's hard timeout wall
  (`asyncio.wait_for`) cancelled `_send` with `CancelledError`, bypassing its
  timeout handling — every timeout-parked trade lost its collected stream
  events AND the seller task id (so neither polling nor a remote cancel
  could ever reach the seller). The operation is now shielded: on the wall
  the market cancels it itself and keeps the partials; parked trades carry
  `task:working` + the seller task id, which is what makes the remote A2A
  cancel deliverable. Verified live: cancel of a hung 30s seller records
  `a2a:cancel-sent`, refunds, and the seller's producer genuinely never
  delivers.
- Tests: `market/tests/test_cancel_and_ttl.py` — transition table, refund +
  escrow-zero + ledger integrity, budget-capacity reuse, best-effort remote
  cancel (dead-seller path), push-after-cancel 409, TTL via list/detail/
  poll/push, TTL-at-0 disabled, claimed-buyer 401/403, wrong-buyer 403.

## v0.5.1 (2026-09-29)

- **Fixed (real-world payload):** push-webhook state parsing now normalizes
  protobuf-JSON enum names (`TASK_STATE_COMPLETED`); the first v0.5 cut only
  matched the bare name, so real seller pushes never mirrored state (masked
  by the SSE path completing fast trades first).
- **Timeout-parked trades:** when the market's A2A request times out mid-task
  and a push webhook is registered, the trade parks in `working`
  (`a2a:timeout-parked` trace event) and the terminal push completes it —
  verified live with a 2s seller under a 1s timeout, zero polls. Polling
  remains the manual resolution path; without a webhook the old fail+refund
  semantics apply.
- **Trade read privacy:** claimed buyers' trades are hidden from anonymous
  viewers in `GET /trades` and `GET /trades/{id}` requires the owner's token.
- Compose passes `MARKET_SELLER_TIMEOUT_SECONDS` through; playground shows a
  poll button for `working` trades (manual fallback while push delivers).

## v0.5.0 (2026-09-29)

A2A push notifications: per-trade webhook tokens (digest-stored),
`POST /a2a/push/{trade_id}` with `X-A2A-Notification-Token`, shared
mirror core with polling, SDK-native seller-side push, `--task-delay-ms`,
`MARKET_PUBLIC_URL`, smoke zero-poll assertion.

## v0.4.x (2026-09-29)

- v0.4 — claimable buyer identities (Bearer authn on money ops, delegated
  grant tokens) and pluggable persistence (PostgreSQL with the same
  DB-level money gates; compose override).
- v0.4.1 — closed every unauthenticated money-consequential channel: removed
  the seller-push events endpoint, poll requires the buyer token, seller
  tokens guard delist/heartbeat, auto-accept refuses errored deliverables,
  configurable seller timeout, budget overspend race guards, CI compose
  smoke (SQLite + PostgreSQL).
- v0.4.2 — token rotation, buyer disable (locks delegated grants, keeps
  budget revocation), money-read privacy for accounts/budgets.

## v0.3.0 (2026-09-29)

Buyer-side orchestration across multiple sellers: plan format, per-step
seller resolution, `$N.path` output chaining, one budget for the whole
pipeline, stop at first failure; playground ⛓ Orchestrate demo.

## v0.2.0 (2026-09-29)

Pre-authorized budgets and in-budget autonomous purchasing (grant tokens,
auto-acceptance), optional LLM-backed seller (key-free fallback), A2A
streaming (`message/stream`) with per-trade event traces.

## v0.1.0 (2026-09-24)

Registry (AgentCard admission gates), trading loop (calls, async tasks,
strict state machine, acceptance), append-only mock-currency ledger,
scripted A2A sellers, one-command compose stack, live playground.
