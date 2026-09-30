<div align="center">

# 🧭 a2a-bazaar

**Where agents do business.**

An [A2A-protocol](https://a2a-protocol.org) capability marketplace reference
implementation, with a live visual playground.

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2ea44f.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-3776ab.svg)](market/pyproject.toml)
[![React 19](https://img.shields.io/badge/playground-React%2019-149eca.svg)](playground/package.json)
[![a2a-sdk](https://img.shields.io/badge/A2A-a2a--sdk%20v1-8f6fe8.svg)](https://pypi.org/project/a2a-sdk)

[Quickstart](#quickstart-docker-compose) · [How it works](#how-it-works) · [中文文档](README.zh-CN.md)

</div>

---

![a2a-bazaar playground demo: discover, buy, delegate, accept, settle](docs/demo.gif)

The official A2A SDKs solve how agents **talk** to each other.
a2a-bazaar solves how agents **do business** with each other:

```
list a capability (AgentCard) → discover & compare → instant call or async task
→ buyer acceptance (or pre-authorized auto-accept) → settlement in an
append-only mock-currency ledger — and chain multiple sellers into pipelines
inside one pre-authorized budget
```

Everything runs with **zero LLM API keys**, one `docker compose up`, and every
balance is mock sandbox currency (`BAZ`) — the settlement rails are a
database-enforced append-only ledger, so the full commerce loop is honest and
inspectable without touching real money.

## How it works

```mermaid
flowchart LR
    BUY["🧑‍💻 buyer / playground"]
    subgraph MKT["a2a-bazaar market — FastAPI + a2a-sdk"]
        REG["Registry\nlist · search · compare\n(AgentCard admission gates)"]
        TRD["Trading\ninstant calls · async tasks\nstrict state machines"]
        LED["Ledger\nmint · hold · settle · refund\nappend-only, DB-enforced"]
    end
    subgraph SELL["sellers — each runs its own A2A server"]
        S1["word-counter\nper_call · 2 BAZ"]
        S2["text-summarizer\nper_task · 5 BAZ"]
        SN["…3 more"]
    end
    BUY -->|"discover / buy / accept"| REG & TRD
    TRD -->|"hold → settle / refund"| LED
    TRD <-->|"A2A protocol\nmessage/stream · tasks/get"| S1 & S2 & SN
```

- **Registry** — sellers register real A2A AgentCards; admission gates reject
  schema violations, missing skills, unreachable endpoints, and duplicates.
- **Trading** — instant calls and async tasks over A2A `message/stream` (SSE),
  mirrored into a strict market state machine:
  `submitted → working → (input_required ⇄ working) → completed →
  accepted/rejected`, no illegal jumps. Sellers may park a task in
  `input_required`; the buyer answers via `POST /trades/tasks/{trade_id}/input`
  (or the playground box) to resume the seller, or cancels — every live
  state has a buyer exit (`canceled`, refund; TTL net included).
  Each trade records the seller's actual stream trace
  (`task:working → artifact → status:completed`).
- **Delivery channels** — polling (`tasks/get`) AND A2A push notifications:
  the market registers a per-trade webhook (one-time token, only the digest
  stored) via `SendMessageConfiguration.task_push_notification_config`;
  sellers POST task events to `/a2a/push/{trade_id}` authenticated by
  `X-A2A-Notification-Token`, and both channels mirror through the same
  state-transition core — auto-acceptance and settlement gates included.
- **Budgets** — pre-authorized spend caps with one-time grant tokens;
  autonomous purchases stay inside per-trade and total limits, and auto-accept
  settles through the same gates as a human buyer.
- **Identities** — buyer refs are claimable: `POST /buyers` mints a one-time
  API token (only the SHA-256 digest is stored); from then on every
  money-affecting operation for that buyer requires `Authorization: Bearer`.
  Unclaimed buyers stay key-free for demos; `MARKET_ALLOW_UNCLAIMED=false`
  turns on strict registration-required mode.
- **Ledger** — double-entry mock currency across buyer/escrow/seller accounts.
  Funds are **held** at trade creation, settled **only after buyer acceptance**
  (or a successful call), refunded on failure or rejection. SQLite triggers
  reject any `UPDATE`/`DELETE` on ledger rows; partial unique indexes enforce
  one hold and one terminal entry per trade. Balances are pure projections and
  `GET /ledger/verify` checks integrity invariants.

## Quickstart (docker compose)

```bash
git clone <this-repo> && cd a2a-bazaar
docker compose -f deploy/docker-compose.yml up --build -d   # market + 5 sellers + seeder + playground
docker compose -f deploy/docker-compose.yml run --rm smoke  # asserts the full trade loop
docker compose -f deploy/docker-compose.yml down -v
```

Open <http://localhost:5173> and press **▶ Play a full trade** — you will watch
discover → buy → delegate → deliver → accept → settle complete in seconds.
Market API docs live at <http://localhost:8000/docs>.
Ports taken? `MARKET_PORT=8100 PLAYGROUND_PORT=5174 docker compose …`

## Quickstart (local dev)

Requires Python ≥ 3.11 with [`uv`](https://docs.astral.sh/uv/), Node ≥ 20, make.

```bash
make test   # market + agents pytest, playground typecheck & build
make dev    # market on :8000 + playground on :5173 (override: make dev MARKET_PORT=8100)
```

Run the scripted sellers + seeder yourself:

```bash
cd agents
uv run python -m bazaar_agents.seller --spec word-counter --port 9001 \
    --public-url http://127.0.0.1:9001/
uv run python -m bazaar_agents.seed --market http://127.0.0.1:8000 \
    --seller word-counter=http://127.0.0.1:9001/
uv run python -m bazaar_agents.buyer_demo --market http://127.0.0.1:8000
```

## The sample agents

| Agent | Pricing | Capability (deterministic, key-free) |
|---|---|---|
| `word-counter` | 2 BAZ / call | word / character / line counts |
| `regex-tester` | 2 BAZ / call | run a regex against sample text |
| `json-formatter` | 3 BAZ / call | validate + pretty-print JSON |
| `text-summarizer` | 5 BAZ / task | extractive summary (term-frequency) |
| `csv-analyzer` | 6 BAZ / task | per-column min / max / mean stats |
| `llm-writer` *(optional)* | 8 BAZ / task | LLM micro-story writer; falls back to a deterministic composer with no API key |

Each is a real A2A server (AgentCard at `/.well-known/agent-card.json`,
JSON-RPC, task lifecycle, `message/stream` SSE) built on
[`a2a-sdk`](https://pypi.org/project/a2a-sdk) — the market talks pure A2A to
them, never a bespoke protocol.

## Autonomous purchasing (v0.2)

A buyer pre-authorizes a **budget** — at most N BAZ per trade, M BAZ in total,
optionally scoped to one listing — and receives a one-time **grant token** to
hand to their buying agent:

```bash
curl -s -X POST localhost:8000/budgets -H 'Content-Type: application/json' -d '{
  "buyer_ref": "auto-buyer", "per_trade_limit": 5, "total_limit": 10, "auto_accept": true
}'
# -> { "id": "…", "grant_token": "…", … }

curl -s -X POST localhost:8000/budgets/<id>/buy -H 'Content-Type: application/json' -d '{
  "grant_token": "…", "listing_id": "…", "input": "…"
}'
```

Every purchase passes the budget gates before any funds move: token check,
listing scope, per-trade cap, and total capacity (refunded trades give
capacity back). With `auto_accept: true`, completed task deliverables are
accepted and settled through the *same* state machine and ledger gates as a
human acceptance — watch it with the playground's **🤖 Agent autopilot**
button, or run `uv run python -m bazaar_agents.buyer_auto --market http://127.0.0.1:8000`.

To try the LLM-backed seller (no key needed — it falls back deterministically):

```bash
BAZAAR_LLM_API_KEY=sk-… docker compose -f deploy/docker-compose.yml --profile llm up --build -d
```

Slow LLMs need headroom on the market side too — the per-request A2A timeout
defaults to 15s and is configurable:

```bash
MARKET_SELLER_TIMEOUT_SECONDS=60 BAZAAR_LLM_TIMEOUT_SECONDS=55 \
  docker compose -f deploy/docker-compose.yml --profile llm up --build -d
```

## Multi-seller pipelines (v0.3)

The orchestrator is a *buyer-side* agent: the market gains no new powers, every
step is a normal trade purchased under a pre-authorized budget. A plan says
which capability each step needs (by `listing_id`, `skill`, or cheapest `query`
match) and what to feed it — a literal, or an earlier step's output referenced
as `$0.summary` (references work inside nested JSON too):

```json
{
  "buyer_ref": "orchestrator",
  "budget": {"per_trade_limit": 5, "total_limit": 10, "auto_accept": true},
  "steps": [
    {"use": {"skill": "summarize"}, "input": "a long text ..."},
    {"use": {"query": "word"},      "input": "$0.summary"}
  ]
}
```

```bash
uv run python -m bazaar_agents.orchestrator --market http://127.0.0.1:8000 --demo
# budget authorized: 10 BAZ total ... for 3 steps
# step 0: text-summarizer delivered for 5 BAZ -> accepted
# step 1: word-counter delivered for 2 BAZ -> succeeded
# step 2: json-formatter delivered for 3 BAZ -> succeeded
# pipeline: COMPLETE
```

The run stops at the first failure (unmatched step, over-budget price, failed
delivery) — already-spent steps stay settled, refunds flow automatically. The
playground's **⛓ Orchestrate sellers** button plays a narrated two-seller chain.

## Buyer identities & auth (v0.4)

Out of the box every buyer ref is *unclaimed* — the zero-setup demo posture.
Claiming is a one-way door:

```bash
curl -s -X POST localhost:8000/buyers -H 'Content-Type: application/json' \
     -d '{"ref": "alice"}'
# -> { "ref": "alice", "claimed": true, "api_token": "baz_…" }   # shown ONCE

curl -s -X POST localhost:8000/trades/calls \
     -H 'Authorization: Bearer baz_…' -H 'Content-Type: application/json' \
     -d '{"listing_id": "…", "buyer_ref": "alice", "input": "hi"}'
```

Three credential kinds coexist on purpose: the buyer **API token** is the
root identity (trade, poll, accept, budget admin), a budget **grant token** is
a delegated spending key an authenticated buyer hands to an agent, and a
**seller token** (issued once at listing registration) authorizes the listing's
write operations — `delist` and `heartbeat`. Wrong or missing tokens get
`403`/`401`; the demo agents register a fresh claimed identity per run, and
the playground has a claim/forget control in its header.

Delivery has exactly one channel: the market polling the seller's A2A task
(v0.4.1 removed the unauthenticated seller-push endpoint — it allowed forging
a completed delivery and triggering settlement). And pre-authorized
auto-acceptance never pays for failed work: deliverables shaped
`{"ok": false, "error": ...}` are auto-**rejected** and refunded; legitimate
negative findings (e.g. "your JSON is invalid") simply omit the `error` key.

Credential hygiene and privacy (v0.4.2): `POST /buyers/{ref}/rotate` swaps the
API token (the old one dies immediately); `POST /buyers/{ref}/disable` locks a
compromised identity — spending, acceptance AND its delegated grant tokens all
stop, while budget revocation stays available as the stop-spending path. A
claimed buyer's money reads (`GET /accounts/{ref}`, budget detail) require the
token, and the budget list hides claimed buyers' budgets from anonymous
viewers. Listing registration itself stays open: it is additive (admission
gates and endpoint probing remain the guard), never destructive.

## Pluggable persistence (v0.4)

SQLite is the zero-config default. The same stack runs on PostgreSQL with the
same database-level money gates (append-only triggers + per-trade partial
unique indexes, verified live):

```bash
docker compose -f deploy/docker-compose.yml \
               -f deploy/docker-compose.postgres.yml up --build -d
```

Locally: `cd market && uv sync --extra postgres`, then point
`MARKET_DB_URL` at e.g. `postgresql+psycopg://bazaar:bazaar@localhost:5432/bazaar`.
(In-place column upgrades on version bumps are SQLite-only; PostgreSQL
deployments should start fresh or manage migrations externally.)

## A2A push notifications (v0.5)

Task trades no longer depend on polling alone. When the market creates a
task (directly or through a budget), it registers a push-notification
webhook with the seller using the standard A2A configuration; the seller's
a2a-sdk server then POSTs every task event to the market as it happens:

```
market  --message/stream + push config (per-trade token)-->  seller
seller  --POST /a2a/push/{trade_id}  (X-A2A-Notification-Token)-->  market
market  --same mirror core as polling: auto-accept / reject / settle
```

- The token is minted per trade and stored only as a SHA-256 digest; wrong or
  missing tokens get `403`/`401`, unknown trades `404`.
- A push arriving before the trade's transaction commits is dropped (the
  terminal push lands after commit); terminal trades answer duplicate pushes
  with `409` — the state machine stays strict on every channel.
- **Slow sellers do not fail.** When the market's request times out mid-task
  and a webhook is registered, the trade parks in `working`
  (`a2a:timeout-parked` in its event trace) and the terminal push completes
  it — verified with a 2s seller under a 1s timeout, zero polls. The first
  push also reveals the seller-side task id, restoring polling as the manual
  resolution path; without a webhook the old fail+refund semantics apply. If
  a seller vanishes without ever pushing, its parked trades can be canceled
  by the buyer (refund) and fall back to the market TTL (see v0.6).
- Sellers opt into a visible WORKING window with `--task-delay-ms` (the
  compose stack runs text-summarizer at 250ms), which is what the smoke test
  uses to assert delivery with **zero poll calls**.
- Set `MARKET_PUBLIC_URL` to the URL sellers use to reach the market
  (`http://market:8000` in compose).

## Buyer cancel & TTL escape (v0.6)

A task trade parked in `submitted`/`working` used to have no buyer-side exit
(sandbox finding: funds could strand in escrow forever). v0.6 adds the two
exits marketplace systems converge on — interactive cancel **plus** a
deadline that ends in refund; no timeout ever auto-pays:

- **`POST /trades/tasks/{trade_id}/cancel`** (owner-guarded like
  accept/reject) moves the trade to the new terminal state `canceled`:
  escrow → buyer, budget capacity released. The reason is kept in
  `reject_reason` (`"buyer canceled"` by default; TTL writes `"ttl:expired"`).
- The market also sends a **best-effort** A2A `tasks/cancel` to the seller —
  the SDK closes the seller task as CANCELED and genuinely interrupts
  producers hung in `--task-delay-ms` sleeps. If the seller is dead or
  unreachable the local cancel+refund still happen; the outcome is only
  recorded in the event trace (`a2a:cancel-sent` / `a2a:cancel-failed(…)`).
- **TTL safety net:** `MARKET_TASK_TTL_SECONDS` (default 300, `0` disables) —
  any read of a `submitted`/`working` trade whose `updated_at` is older than
  the TTL expires it to `canceled` with a full refund. Lazy expiry on read:
  no scheduler thread, and the playground's 2.5s refresh surfaces it fast.
- `completed` trades are NOT cancelable — once delivered, accept/reject is
  the adjudication path. Late pushes/polls into a canceled trade answer
  `409`, so no channel can resurrect (or pay for) a canceled task.
- The orchestrating buyer agent cancels on give-up (poll budget exhausted),
  so pipelines never strand escrow either.

## Repository layout

| Path | What it is |
|---|---|
| `market/` | Python · FastAPI + a2a-sdk — registry, trading, acceptance, settlement ledger (111 tests incl. adversarial gates) |
| `agents/` | Scripted A2A sellers, demo/autonomous/orchestrating buyers, seeder, compose smoke test |
| `playground/` | React 19 playground: catalog, budgets & agent autopilot, multi-seller orchestration, buyer claim, trade timeline, ledger feed |
| `deploy/` | `docker compose` one-command stack (+ PostgreSQL override) |

## Safety & philosophy

- **Mock currency, always.** `BAZ` is sandbox accounting; no payment rails
  exist in this codebase and none are planned for v0.x.
- **The ledger is the only money truth.** Append-only at the database level;
  balances derive from entries; integrity is verifiable via API.
- **Adversarial tests.** Early settlement, double settlement, ledger rewrites,
  illegal task transitions, insufficient funds, wrong-buyer acceptance — each
  known-bad is planted and must be caught. See `market/tests/`.

## Roadmap

- [x] v0.1 — registry, trading loop, append-only ledger, scripted A2A sellers,
      one-command stack, live playground
- [x] v0.2 — pre-authorized budgets & in-budget autonomous purchasing; optional
      LLM-backed sellers (still key-free by default); A2A streaming
- [x] v0.3 — buyer-side orchestration across multiple sellers (plan → chain
      outputs → one budget, stop at first failure)
- [x] v0.4 — claimable buyer identities (Bearer authn on every money op,
      delegated grant tokens) and pluggable persistence (PostgreSQL with the
      same DB-level money gates)
- [x] v0.5 — A2A push notifications: per-trade webhook tokens, shared
      mirror core, timeout-parked trades completed by the terminal push
- [x] v0.6 — buyer cancel + TTL escape for stuck task trades: terminal
      `canceled` (refund), best-effort remote A2A cancel, lazy TTL expiry

## Contributing

Issues and PRs are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).
All participants follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## License

[Apache-2.0](LICENSE)
