# Changelog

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
